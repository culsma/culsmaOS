"""Round trips through a shared module dock under one run-owned reservation."""
from dataclasses import dataclass

from culsma_os.driver_framework.models import PlanContext
from culsma_os.device_manager.layout.models import CarrierRef, LabwareMoveIntent, LayoutSnapshot
from .execution import PreparedProcessingRounds


@dataclass(frozen=True)
class DockedProcessingRounds(PreparedProcessingRounds):
    layout: LayoutSnapshot
    routes: tuple

    @classmethod
    def prepare(cls, request, rounds, bound, module, layout, device, placement):
        bindings = {b.reference: b for b in layout.bindings}
        plates = [bindings[r.targets[0]].labware for r in rounds.intents]
        modules = rounds.selected_modules() if rounds.module_ids else (module,) * len(plates)
        _, positions = placement.positions()
        routes = {}
        for plate, selected in zip(plates, modules, strict=True):
            dock = f'module:{selected}'
            if positions.get(plate) == dock:
                identities = {(b.carrier_namespace, b.carrier_id, b.carrier_instance_id)
                              for b in layout.bindings if b.labware == plate}
                if len(identities) != 1:
                    raise ValueError('MOTION_TYPED_CARRIER_REQUIRED')
                routes[plate] = (CarrierRef(*identities.pop()), dock, dock)
            else:
                routes.update(placement.round_routes(layout.bindings, [plate], selected, positions))
        parent = request.pending.effect_id
        children = [f'{parent}/round/{n}' for n in range(1, len(plates) + 1)]
        caps = device.processing_modules(bound)
        waves = cls.waves(rounds.intents, modules, plates, caps)
        wave_ids = {str(n): f'{parent}/round/wave/{n}' for n,w in enumerate(waves) if len(w)>1}
        resources = {*(f'module:{m}' for m in modules), 'gripper', *(f'slot:{p}' for _, h, d in routes.values() for p in (h, d)),
                     *(f'{b.labware}:{b.well}' for b in layout.bindings)}
        context = PlanContext(request.run_id, device.device_id, device.mode, device.configuration_revision,
                              layout.revision, device.calibration_revision, tuple(sorted({*device.shared_resources,
                                  *(f'{device.mode}:{device.device_id}:{r}' for r in resources)})))
        return cls(parent, bound, context, rounds.intents, {
            'processing_rounds': True, 'operation_kind': bound.capability, 'resource_requirements': {},
            'member_effect_ids': [wave_ids[str(n)] if len(w)>1 else children[w[0]] for n,w in enumerate(waves)],
            'member_step_ids': [wave_ids[str(n)] if len(w)>1 else rounds.intents[w[0]].step_id for n,w in enumerate(waves)],
            'load_effect_ids': children, 'waves': waves, 'wave_effect_ids': wave_ids,
            'module_ids': list(modules)},
            layout, tuple((p, *routes[p]) for p in plates))

    @staticmethod
    def waves(intents, modules, plates, capabilities):
        result, active, devices, loads, previous = [], [], set(), set(), None
        for i,(intent,module,plate) in enumerate(zip(intents,modules,plates,strict=True)):
            key = (intent.capability, getattr(intent,'temperature_celsius',None),
                   getattr(intent,'rate_rpm',None), intent.duration_seconds,
                   tuple(getattr(intent,'environment_conditions',())))
            enabled = capabilities[module].get('parallel_processing') is True
            if active and (not enabled or key != previous or module in devices or plate in loads):
                result.append(tuple(active)); active,devices,loads=[],set(),set()
            if not enabled:
                result.append((i,)); previous=None
                continue
            active.append(i); devices.add(module); loads.add(plate); previous=key
        if active: result.append(tuple(active))
        return tuple(result)

    def check_dispatch(self, scheduler, permit):
        scheduler.resource.validate_active_permit(permit)
        scheduler.space.validate_snapshot(self.context.run_id, self.layout.revision)
        if scheduler.evidence.cancellation_requested(self.context.run_id):
            raise ValueError('PROCESSING_ROUNDS_CANCELLED')

    def move(self, scheduler, permit, attempt, index, phase):
        motion = scheduler.motions.motion
        plate, carrier, home, dock = self.routes[index]
        if home == dock: return
        self.check_dispatch(scheduler,permit)
        revision, positions = motion.positions()
        source, destination = (home,dock) if phase=='load' else (dock,home)
        motion.placement.project_move(plate,source,destination,(revision,positions))
        intent = LabwareMoveIntent(f'{self.members[index].step_id}/{phase}',carrier,plate,source,destination,revision)
        child = self.description['load_effect_ids'][index]
        plan = scheduler.gateway.prepare_motion(f'{child}/{phase}',intent,self.context)
        self.dispatch_member(scheduler, plan, permit, attempt)

    def dispatch(self, scheduler, permit, attempt):
        from culsma_os.device_manager.instruments.execution_models import ProcessingWaveIntent
        for number, wave in enumerate(self.description['waves']):
            for index in wave: self.move(scheduler,permit,attempt,index,'load')
            self.check_dispatch(scheduler,permit)
            _,positions = scheduler.motions.motion.positions()
            if any(positions.get(self.routes[i][0]) != self.routes[i][3] for i in wave):
                raise ValueError('PROCESSING_LABWARE_NOT_DOCKED')
            if len(wave)>1:
                child = self.description['wave_effect_ids'][str(number)]
                intent = ProcessingWaveIntent(child,tuple(self.members[i] for i in wave))
            else:
                child = self.description['load_effect_ids'][wave[0]]
                intent = self.members[wave[0]]
            plan = scheduler.gateway.prepare_processing(child,intent,self.context,self.layout.bindings)
            self.dispatch_member(scheduler, plan, permit, attempt)
            for index in wave: self.move(scheduler,permit,attempt,index,'unload')
        return scheduler.evidence.complete_group(attempt)
