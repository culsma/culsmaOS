"""Round trips through a shared module dock under one run-owned reservation."""
from dataclasses import dataclass

from culsma_os.driver_framework.models import PlanContext
from culsma_os.workspace_manager.models import LabwareMoveIntent, LayoutSnapshot
from .capacity import PreparedProcessingRounds


@dataclass(frozen=True)
class DockedProcessingRounds(PreparedProcessingRounds):
    layout: LayoutSnapshot
    routes: tuple

    @classmethod
    def prepare(cls, request, rounds, bound, module, layout, device, placement):
        bindings = {b.reference: b for b in layout.bindings}
        plates = [bindings[r.targets[0]].labware for r in rounds.intents]
        routes = placement.round_routes(layout.bindings, plates, module)
        parent = request.pending.effect_id
        children = [f'{parent}/round/{n}' for n in range(1, len(plates) + 1)]
        resources = {f'module:{module}', 'gripper', *(f'slot:{p}' for _, h, d in routes.values() for p in (h, d)),
                     *(f'{b.labware}:{b.well}' for b in layout.bindings)}
        context = PlanContext(request.run_id, device.device_id, device.mode, device.configuration_revision,
                              layout.revision, device.calibration_revision, tuple(sorted({*device.shared_resources,
                                  *(f'{device.mode}:{device.device_id}:{r}' for r in resources)})))
        return cls(parent, bound, context, rounds.intents, {
            'processing_rounds': True, 'operation_kind': bound.capability, 'resource_requirements': {},
            'member_effect_ids': children, 'member_step_ids': [r.step_id for r in rounds.intents]},
            layout, tuple((p, *routes[p]) for p in plates))

    def dispatch(self, scheduler, permit, attempt):
        motion = scheduler.motions.motion
        for child, intent, (plate, carrier, home, dock) in zip(
                self.description['member_effect_ids'], self.members, self.routes, strict=True):
            for phase in ('load', 'process', 'unload'):
                scheduler.resource.validate_active_permit(permit)
                scheduler.space.validate_snapshot(self.context.run_id, self.layout.revision)
                if scheduler.evidence.cancellation_requested(self.context.run_id):
                    raise ValueError('PROCESSING_ROUNDS_CANCELLED')
                revision, positions = motion.positions()
                if phase == 'process':
                    if positions.get(plate) != dock:
                        raise ValueError('PROCESSING_LABWARE_NOT_DOCKED')
                    plan = scheduler.gateway.prepare_processing(child, intent, self.context, self.layout.bindings)
                else:
                    source, destination = (home, dock) if phase == 'load' else (dock, home)
                    motion.project_move(plate, source, destination, (revision, positions))
                    move = LabwareMoveIntent(f'{intent.step_id}/{phase}', carrier, plate, source, destination, revision)
                    plan = scheduler.gateway.prepare_motion(f'{child}/{phase}', move, self.context)
                self.dispatch_member(scheduler, plan, permit, attempt, phase != 'process')
        return scheduler.evidence.complete_group(attempt)
