"""Capacity scheduling for treatments that release their load after each round."""
from dataclasses import replace

from culsma_os.driver_framework.models import DeviceRounds
from .execution import InstrumentExecutionPreparationInteractor


class LoadRoundPreparationInteractor(InstrumentExecutionPreparationInteractor):
    def select_module(self, intent, layout, device, physical_positions):
        bindings = {binding.reference: binding for binding in layout.bindings}
        if len(bindings) != len(layout.bindings) or not intent.targets or any(t not in bindings for t in intent.targets):
            raise ValueError('PROCESSING_TARGET_UNBOUND')
        plates = {bindings[t].labware for t in intent.targets}
        if len(plates) == 1:
            return super().select_module(intent, layout, device, physical_positions)
        candidates = [(name, cap) for name, cap in device.processing_modules(intent).items()
                      if cap.keys() & {'plates_per_round', 'holders_per_round'} and plates <= set(cap['labware'])]
        if len(candidates) > 1:
            compatible = []
            for name, capability in candidates:
                try:
                    self.validate_method(intent, capability)
                except ValueError:
                    continue
                compatible.append((name, capability))
            candidates = compatible
        if len(candidates) != 1:
            raise ValueError('PROCESSING_MODULE_SCOPE')
        module, capability = candidates[0]
        if 'holders_per_round' in capability:
            self.holder_units(intent, bindings, capability)
        for plate in plates:
            exposed = self.exposed_wells(intent, bindings, plate, capability)
            if any(b.labware == plate and b.reference not in intent.targets
                   and (exposed is None or b.well in exposed) for b in bindings.values()):
                raise ValueError('PROCESSING_COLLATERAL_EXPOSURE')
        if capability.get('round_exchange') == 'os_dock':
            if capability['plates_per_round'] != 1:
                raise ValueError('PROCESSING_DOCK_CAPACITY_INVALID')
            if self.placement is None:
                raise ValueError('PROCESSING_ROUND_MOTION_UNAVAILABLE')
            self.placement.round_routes(bindings.values(), plates, module, physical_positions)
        elif self.placement is not None:
            for plate in plates:
                self.placement.require_module(plate, module, physical_positions)
        return bindings, bindings[intent.targets[0]].labware, module, capability

    def bind_selected(self, intent, selection, physical_positions):
        bindings, _, module, capability = selection
        if capability.get('round_exchange') == 'os_dock' and len({bindings[t].labware for t in intent.targets}) > 1:
            # select_module has checked every home slot, the shared dock and collateral exposure.
            return self.validate_method(intent, capability), module
        return super().bind_selected(intent, selection, physical_positions)

    def exposed_wells(self, intent, bindings, labware, capability):
        if 'holders_per_round' not in capability:
            return super().exposed_wells(intent, bindings, labware, capability)
        self.holder_units(intent, bindings, capability)
        return {bindings[t].well for t in intent.targets if bindings[t].labware == labware}

    @staticmethod
    def holder_units(intent, bindings, capability):
        """A removable holder is indivisible, even when it carries several tubes."""
        units = {}
        for index, target in enumerate(intent.targets):
            binding = bindings[target]
            groups = capability.get('exposure_groups', {}).get(binding.labware, ())
            matches = [tuple(group) for group in groups if binding.well in group]
            if len(matches) != 1:
                raise ValueError('PROCESSING_MODULE_SCOPE')
            units.setdefault((binding.labware, matches[0]), []).append(index)
        for (_, group), indices in units.items():
            wells = {bindings[intent.targets[i]].well for i in indices}
            if wells != set(group) or len(wells) != len(indices):
                raise ValueError('PROCESSING_MODULE_SCOPE')
        return list(units.values())

    @classmethod
    def plan_rounds(cls, bound, layout, state, capability):
        keys = capability.keys() & {'plates_per_round', 'holders_per_round'}
        if not keys:
            return bound, ()
        if len(keys) != 1:
            raise ValueError('PROCESSING_LOAD_CAPACITY_INVALID')
        key, = keys
        capacity = capability[key]
        if type(capacity) is not int or capacity < 1:
            raise ValueError('PROCESSING_LOAD_CAPACITY_INVALID')
        bindings = {b.reference: b for b in layout.bindings}
        if key == 'holders_per_round':
            units = cls.holder_units(bound, bindings, capability)
        else:
            by_plate = {}
            for index, target in enumerate(bound.targets):
                by_plate.setdefault(bindings[target].labware, []).append(index)
            units = list(by_plate.values())
        if len(units) <= capacity:
            return bound, ()
        volumes = getattr(bound, 'material_volumes', ())
        if volumes and len(volumes) != len(bound.targets):
            raise ValueError('PROCESSING_VOLUME_TARGET_MISMATCH')
        rounds = []
        for offset in range(0, len(units), capacity):
            indices = sorted(i for unit in units[offset:offset + capacity] for i in unit)
            changes = {'material_volumes': tuple(volumes[i] for i in indices)} if volumes else {}
            rounds.append(replace(bound, step_id=f'{bound.step_id}/round/{len(rounds) + 1}',
                                  targets=tuple(bound.targets[i] for i in indices), **changes))
        return DeviceRounds(tuple(rounds)), ()
