"""Assign complete plates to configured, compatible modules before dispatch.

This plans an ordered queue; it does not claim concurrent vendor execution.
"""
from dataclasses import replace

from culsma_os.driver_framework.models import DeviceRounds


class ProcessingPoolPlanner:
    def subset(self, intent, indices, step_id=None):
        volumes = getattr(intent, 'material_volumes', ())
        if volumes and len(volumes) != len(intent.targets):
            raise ValueError('PROCESSING_VOLUME_TARGET_MISMATCH')
        changes = {'material_volumes': tuple(volumes[i] for i in indices)} if volumes else {}
        return replace(intent, targets=tuple(intent.targets[i] for i in indices),
                       step_id=step_id or intent.step_id, **changes)

    def plan(self, intent, layout, device, router, positions=None):
        if intent.capability not in ('thermal_hold', 'orbital_shake'):
            return None
        modules = {name: cap for name, cap in device.processing_modules(intent).items()
                   if 'plates_per_round' in cap}
        if len(modules) < 2:
            return None
        bindings = {b.reference: b for b in layout.bindings}
        if len(bindings) != len(layout.bindings) or not intent.targets or any(t not in bindings for t in intent.targets):
            raise ValueError('PROCESSING_TARGET_UNBOUND')
        units = {}
        for i, target in enumerate(intent.targets):
            units.setdefault(bindings[target].labware, []).append(i)
        if any(b.labware in units and b.reference not in intent.targets for b in layout.bindings):
            raise ValueError('PROCESSING_COLLATERAL_EXPOSURE')
        choices, policies = {}, {}
        for plate, indices in units.items():
            choices[plate] = []
            rejected = []
            child = self.subset(intent, indices)
            for name, cap in sorted(modules.items()):
                if plate not in cap['labware']:
                    continue
                capacity = cap['plates_per_round']
                if type(capacity) is not int or capacity < 1:
                    raise ValueError('PROCESSING_LOAD_CAPACITY_INVALID')
                owner = router.preparer_for(intent.capability, cap)
                try:
                    owner.validate_method(child, cap)
                    self.validate_location(owner.placement, layout, plate, name, cap, positions)
                except ValueError as error:
                    rejected.append(f'{name}: {error}')
                    continue
                choices[plate].append(name)
                policies[name] = owner
            if not choices[plate]:
                detail = '; '.join(rejected) or 'No available module accepts this labware'
                raise ValueError(f'PROCESSING_POOL_NO_ROUTE: {plate}: {detail}')
        # A heater and incubator are distinct treatment choices, not an implicit pool.
        if len({type(owner) for owner in policies.values()}) != 1:
            return None
        assignments = self.assign(choices, modules)
        queues = {name: [p for p in units if assignments[p] == name] for name in sorted(policies)}
        children, selected = [], []
        while any(queues.values()):
            for name, plates in queues.items():
                take = plates[:modules[name]['plates_per_round']]
                del plates[:len(take)]
                if not take:
                    continue
                indices = sorted(i for p in take for i in units[p])
                child = self.subset(intent, indices, f'{intent.step_id}/round/{len(children) + 1}')
                children.append(policies[name].validate_method(child, modules[name]))
                selected.append(name)
        return DeviceRounds(tuple(children), module_ids=tuple(selected))

    def assign(self, choices, modules):
        """Place the most constrained plates first, balancing capacity-normalized loads."""
        counts = dict.fromkeys(modules, 0)
        result = {}
        for plate in sorted(choices, key=lambda p: len(choices[p])):
            module = min(choices[plate], key=lambda m: (counts[m] / modules[m]['plates_per_round'], m))
            result[plate] = module
            counts[module] += 1
        return result

    def validate_location(self, placement, layout, plate, module, capability, positions):
        if capability.get('round_exchange') == 'os_dock':
            if capability['plates_per_round'] != 1:
                raise ValueError('PROCESSING_DOCK_CAPACITY_INVALID')
            if placement is None:
                raise ValueError('PROCESSING_ROUND_MOTION_UNAVAILABLE')
            current = placement.positions()[1] if positions is None else positions
            if current.get(plate) == f'module:{module}':
                placement.require_module(plate, module, current)
            else:
                placement.round_routes(layout.bindings, [plate], module, current)
        elif placement is not None:
            placement.require_module(plate, module, positions)
