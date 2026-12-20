"""Project reachable declarations through the public runtime without device effects."""
from copy import deepcopy
from culsma.pipeline.plan_nodes import PlanStepTree
from culsma.runtime.material.args import arg_string
from .actions import ProgramAdmission
from .actions import ActionMapping
from .workflow_simulation import WorkflowSimulationInteractor
from .processing_preparation import ProcessingIntentInteractor
from culsma.driver.interface import DriverResult, ExecutionStatus, GroupDriverResult
from culsma.runtime.executor import run
from culsma_os.driver_framework.adapters.semantic import LanguageActionAdapter


class SetupRequirementsError(ValueError):
    """A loading capability gap, with structured evidence for UI and MCP."""
    def __init__(self, code, message, items=(), action=None):
        super().__init__(code + ': ' + message)
        self.diagnostics = [{'code': code, 'message': message, 'items': list(items),
            'basis': 'language_projection', 'physical_observation': False,
            'action': action or 'This program needs an explicit device mapping for its separation outputs. No device operation has been dispatched.'}]


class SetupRequirementsInteractor:
    def __init__(self, codec, processing_devices=None):
        self.codec = codec
        self.processing_devices = processing_devices

    def inspect(self, checkpoint, *, processing_capabilities=None):
        data = self.codec.loads(checkpoint)
        host = ProgramAdmission()
        if any(d.severity == 'error' for d in host.validate_plan(data['plan'], WorkflowSimulationInteractor.routes(data))):
            raise ValueError('SETUP_PROGRAM_UNSUPPORTED')
        effects = SetupDeclarationProjectionInteractor(data, self.codec, processing_capabilities,
                                                        self.processing_devices)
        result = run(data['plan'], LanguageActionAdapter(effects), data['initial_state'], max_scheduler_rounds=10000)
        if not result.ok:
            raise ValueError('SETUP_PROGRAM_UNSUPPORTED')
        effects.capture_initial_containers(result.state.artifacts.get('material_state', {}))
        unplaced = [output for output in effects.derived_outputs.values()
                    if output['program_kind'] != 'magnetic_program']
        if unplaced:
            raise SetupRequirementsError('SETUP_SEPARATION_OUTPUT_MAPPING_REQUIRED',
                'Named separation outputs are material fractions, not declared labware. '
                'The current execution path has no physical-location mapping for these fractions.',
                unplaced)
        material = {'containers': effects.containers}
        allocations = {s.step_id: s for p in data['plan'].plans for s in PlanStepTree.leaves(p.steps) if s.op == 'AllocContainer'}
        demands = []
        for identity, container in material['containers'].items():
            metadata = container.get('metadata', {})
            allocation = metadata.get('allocation_step_id')
            if allocation not in allocations or metadata.get('kind') not in {None, 'tube', 'well'}:
                raise ValueError('SETUP_EXTERNAL_MATERIAL_UNSUPPORTED')
            step = allocations[allocation]
            row = {'allocation_id': allocation, 'container_id': identity, 'kind': metadata.get('kind') or 'container',
                   'name': metadata.get('allocation_name') or identity, 'capacity_uL': metadata['capacity_uL'],
                   'initial_volume_uL': container.get('volume_uL', 0),
                   'initial_contents': deepcopy(container.get('component_quantities', container.get('components', {})))}
            if identity in effects.processing_placements:
                row['processing_labware'] = sorted(effects.processing_placements[identity])
            if metadata.get('kind') == 'well':
                namespace, carrier = arg_string(step.args.get('container_namespace')), arg_string(step.args.get('carrier_id'))
                position = arg_string(step.args.get('carrier_position'))
                if (arg_string(step.args.get('carrier_kind')) != 'plate'
                        or not all(isinstance(value, str) and value for value in (namespace, carrier, position))):
                    raise SetupRequirementsError('SETUP_WELL_DECLARATION_REQUIRED',
                        'A standalone well has no declared plate or well position for physical loading.',
                        [{'allocation_id': allocation, 'name': row['name']}],
                        action='Declare a plate-bound well, or use container(...) with an explicit loading binding. '
                               'No device operation has been dispatched.')
                from culsma_os.program_manager.placement.address_bindings import WorkspaceAddressBindings
                geometry = WorkspaceAddressBindings.well_geometry_requirement(step, metadata)
                row.update(carrier=namespace + ':' + carrier, well=arg_string(step.args.get('carrier_position')),
                           geometry=list(geometry) if geometry is not None else None)
            demands.append(row)
        return demands


class SetupDeclarationProjectionInteractor(ActionMapping):
    """Keep each container's initial declaration, before projected physical effects."""
    projection_only = True

    def __init__(self, data, codec, processing_capabilities=None, processing_devices=None):
        super().__init__(data, codec)
        self.containers = {}
        self.derived_outputs = {}
        self.processing_placements = {}
        self.processing_capabilities = processing_capabilities or {}
        self.processing_devices = processing_devices
        self.processing_intents = ProcessingIntentInteractor()

    def record_processing_placements(self, request):
        step = request.driver_step
        if not self.processing_capabilities or step.op not in self.processing_intents.planners:
            return
        try:
            intent = self.processing_intents.resolve(self.prepare_effect(request))
        except ValueError:
            # The execution preflight reports the precise unsupported operation.
            return
        modules = self.processing_capabilities.get(intent.capability, {})
        if not modules:
            return
        compatible = (self.processing_devices.compatible_labware(intent, modules) if self.processing_devices is not None
                      else {labware for module in modules.values() for labware in module['labware']})
        if not compatible:
            return
        for target in intent.targets:
            self.processing_placements.setdefault(target.container_id, set(compatible)).intersection_update(compatible)

    def capture_initial_containers(self, material):
        for identity, container in material.get('containers', {}).items():
            if identity not in self.derived_outputs:
                self.containers.setdefault(identity, deepcopy(container))

    def record_separation_outputs(self, request):
        step = request.runtime_step
        delta = request.material_result.delta
        for slot, identity in delta.get('slots', {}).items():
            if identity != delta.get('source'):
                self.derived_outputs[identity] = {'container_id': identity,
                    'producer_step_id': step.step_id, 'source_container_id': delta['source'],
                    'part': slot, 'program_kind': delta.get('program_kind')}

    def execute_prepared(self, request):
        step = request.driver_step
        simulated = WorkflowSimulationInteractor.execute_step(self.data, step, projection=True)
        if simulated is not None:
            return simulated
        if step.op == 'sep':
            self.record_separation_outputs(request)
        if step.op not in self.bootstrap_ops:
            self.capture_initial_containers(request.before_material_state)
            self.record_processing_placements(request)
        return DriverResult.from_status(ExecutionStatus.PROJECTED, 'SETUP_PRIVATE_PROJECTION', {'projection_only': True})

    def execute_group(self, request):
        self.capture_initial_containers(request.members[0].before_material_state)
        return GroupDriverResult(request.member_ids, tuple(
            DriverResult.from_status(ExecutionStatus.PROJECTED, 'SETUP_PRIVATE_PROJECTION', {'projection_only': True}) for _ in request.members))
