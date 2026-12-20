"""Own preparation, operator attestation and a dispatch gate over the original runner."""
from collections.abc import Callable
from copy import deepcopy
from culsma_os.system.layout.ports import WorkspaceCatalogueReadPort
from datetime import datetime, timezone
from culsma_os.program_manager.interactors.workspace import WorkspaceCheckpointInteractor


class SetupPreflightRejected(ValueError):
    def __init__(self, diagnostics):
        super().__init__('SETUP_PREFLIGHT_REJECTED')
        self.diagnostics = deepcopy(diagnostics)


class RunSetup:
    def __init__(self, repository, tasks, state, host, codec, requirements, planner, catalogue, snapshot, reservations, evidence, workspaces, device,
                 *, resolve_prefix: Callable[[str, dict], tuple] | None = None):
        self.repository, self.tasks, self.state, self.host = repository, tasks, state, host
        self.codec, self.requirements, self.planner = codec, requirements, planner
        self.catalogue, self.snapshot = deepcopy(catalogue), snapshot
        self.reservations, self.evidence = reservations, evidence
        self.workspaces, self.device = workspaces, device
        self.resolve_prefix = resolve_prefix

    def enabled(self):
        return self.snapshot.setup_required

    def get(self, run_id):
        return self.repository.get(run_id)

    def read_catalogue(self):
        catalogue = self.device.readiness.describe_workspace()
        self.snapshot.verify_workspace_capabilities(catalogue)
        return catalogue

    def refresh_catalogue(self, run_id):
        self.device.select_simulation_run(run_id)
        self.device.restore_consumables(self.snapshot.device_id, self.evidence)
        self.catalogue = self.read_catalogue()
        return self.catalogue

    def save_plan(self, run_id, document, previous):
        document['fingerprint'] = self.codec.fingerprint(document)
        phase = 'planned'
        if not document.get('restart'):
            self.device.prepare_simulation_loading(run_id, document)
            if previous['phase'] in {'loading', 'confirmed'}:
                phase = 'loading'
        document.update(phase=phase, confirmation=None)
        return self.repository.save(run_id, document, previous['revision'])

    def plan(self, run_id, preferences=None):
        with self.reservations.station_guard():
            record = self.tasks.get(run_id)
            if (record.body_outcome is not None or record.status not in {'awaiting_setup', 'ready'}
                    or self.evidence.attempts_for_run(run_id)):
                raise ValueError('SETUP_EXECUTION_ALREADY_STARTED')
            data = self.codec.loads(record.checkpoint)
            if data['confirmed'] or data['pending'] is not None:
                raise ValueError('SETUP_EXECUTION_ALREADY_STARTED')
            try:
                previous = self.get(run_id)
            except KeyError:
                previous = {'revision': 0, 'phase': 'planned'}
            self.refresh_catalogue(run_id)
            demands = self.requirements.inspect(record.checkpoint,
                processing_capabilities=self.catalogue.get('processing_capabilities'))
            workspace = WorkspaceCheckpointInteractor(self.codec).read(data)
            preferences = self.planner.initial_preferences(workspace, preferences)
            result = self.planner.plan(demands, self.catalogue, preferences)
            identity = {'plan': data['plan_fingerprint'], 'initial': data['initial_fingerprint'],
                        'configuration': self.snapshot.configuration_revision, 'catalogue': self.codec.fingerprint(self.catalogue)}
            if 'workflow_fingerprint' in data:
                identity['workflow'] = data['workflow_fingerprint']
            document = {'schema': 'culsma_run_setup_v1', 'run_id': run_id, 'identity': identity,
                        'preferences': deepcopy(preferences or {}), **result}
            workspace = {'schema': 'culsma_run_workspace_v1', 'id': 'setup-' + run_id,
                         'plan_fingerprint': data['plan_fingerprint'], 'bindings': result['bindings'],
                         'routes': self.routes_for_setup(data),
                         **({'counterbalance': result['counterbalance']} if 'counterbalance' in result else {})}
            if workspace['routes']:
                document['routes'] = deepcopy(workspace['routes'])
            options = {"workflow_simulation": data["workflow_simulation"]} if "workflow_simulation" in data else {}
            checkpoint = self.host.create(data['plan'], data['initial_state'], run_id, **options)
            checkpoint = WorkspaceCheckpointInteractor(self.codec).attach(checkpoint, workspace)
            self.state.replace_setup(run_id, checkpoint)
            self.workspaces.invalidate(run_id)
            projected = self.codec.loads(self.host.prepare_next_action(checkpoint))
            if any(d.severity == 'error' for d in projected['diagnostics']):
                blocked = self.codec.loads(checkpoint)
                blocked['preflight'] = projected.get('preflight') or {'status': 'rejected',
                    'diagnostics': [d.to_dict() for d in projected['diagnostics']]}
                self.state.replace_setup(run_id, self.codec.dumps(blocked))
                raise SetupPreflightRejected(blocked['preflight']['diagnostics'])
            document['preflight'] = deepcopy(projected.get('preflight'))
            return self.save_plan(run_id, document, previous)

    def restart_catalogue_identity(self, catalogue):
        # The loading checklist shows current stock. Preflight checks it again at
        # confirmation. Only the installed layout is an invariant across sessions.
        return self.codec.fingerprint({k: v for k, v in catalogue.items() if k != 'supplies'})

    def restart_preflight(self, run_id, restart):
        data = self.host.decode_checkpoint(self.tasks.get(run_id).checkpoint)
        completed = [item.effect_id for item in data['confirmed']] + restart['unit_ids']
        report, diagnostics = self.host.preflight.inspect(
            data['plan'], data['initial_state'], data['scope_id'], completed=completed,
            workflow=data.get('workflow_simulation'), counterbalance=data['workspace'].get('counterbalance'))
        if diagnostics:
            raise SetupPreflightRejected(report['diagnostics'])
        return report

    def plan_restart(self, run_id, attempt, candidate, prefix, remaining):
        """Use the original bindings and the expected material at the interruption."""
        previous = self.get(run_id)
        restart = {**deepcopy(candidate), 'unit_ids': [u.effect_id for u in prefix],
                   'physical_observation': False}
        if previous.get('restart') == restart:
            if previous.get('confirmation'):
                raise ValueError('SETUP_ALREADY_CONFIRMED')
            return self.state.await_restart_setup(run_id)
        catalogue = self.refresh_catalogue(run_id)
        if (attempt.context['configuration_revision'] != self.snapshot.configuration_revision
                or attempt.mode != self.snapshot.mode or attempt.context['device_id'] != self.snapshot.device_id):
            raise ValueError('SETUP_PLAN_STALE')
        document = deepcopy(previous)
        for key in ('confirmation', 'phase', 'revision', 'fingerprint'):
            document.pop(key, None)
        document['identity']['catalogue'] = self.restart_catalogue_identity(catalogue)
        document['supplies'] = deepcopy(catalogue.get('supplies', []))
        document['restart'] = restart
        document['preflight'] = self.restart_preflight(run_id, restart)
        current = remaining.physical_material_state()['containers']
        for item in document['items']:
            container = current.get(item['container_id'])
            if container is not None:
                item['initial_volume_uL'] = container.get('volume_uL', 0)
                item['initial_contents'] = deepcopy(container.get('component_quantities', container.get('components', {})))
        document['scope'] = ('Verify completed steps and restore the expected state before the interrupted step. '
                             'Values are totals, not additional loads. No physical measurement was made.')
        for condition in restart['conditions']:
            positions = {item['address']['labware'] for item in document['items']
                         if item['container_id'] in condition['targets']}
            if len(positions) != 1:
                raise ValueError('SETUP_PLAN_STALE')
            document['scope'] += (f" Confirm {positions.pop()} remains on {condition['module_id']}. "
                                  "The layout shows the original location.")
        document['loadout'] = self.planner.loading_checklist(
            document['items'], document.get('counterbalance'), review=document['scope'])
        self.planner.validate_restart_locations(document['loadout'], catalogue)
        self.save_plan(run_id, document, previous)
        return self.state.await_restart_setup(run_id)

    def routes_for_setup(self, data):
        """Preserve explicit program routes, including an intentional empty override."""
        from culsma_os.program_manager.placement.address_bindings import WorkspaceAddressBindings
        return deepcopy(WorkspaceAddressBindings.select_routes(data.get('workspace'),
            self.snapshot.motion_capabilities.get('before_steps', {})))

    def validate(self, run_id, fingerprint):
        value = self.get(run_id)
        data = self.codec.loads(self.tasks.get(run_id).checkpoint)
        if (data.get('preflight') or {}).get('status') == 'rejected':
            raise SetupPreflightRejected(data['preflight']['diagnostics'])
        identity = {'plan': data['plan_fingerprint'], 'initial': data['initial_fingerprint'],
                    'configuration': self.snapshot.configuration_revision, 'catalogue': self.codec.fingerprint(self.catalogue)}
        if value.get('restart'):
            identity['catalogue'] = self.restart_catalogue_identity(self.catalogue)
        if 'workflow_fingerprint' in data:
            identity['workflow'] = data['workflow_fingerprint']
        if (value['fingerprint'] != fingerprint or value['identity'] != identity
                or data.get('workspace', {}).get('bindings') != value['bindings']
                or data.get('workspace', {}).get('routes', {}) != value.get('routes', {})
                or data.get('workspace', {}).get('counterbalance') != value.get('counterbalance')):
            raise ValueError('SETUP_PLAN_STALE')
        payload = {k: v for k, v in value.items() if k not in {'revision', 'fingerprint', 'phase', 'confirmation'}}
        if self.codec.fingerprint(payload) != fingerprint:
            raise ValueError('SETUP_PLAN_INVALID')
        return value

    def begin_loading(self, run_id, fingerprint):
        with self.reservations.station_guard():
            value = self.validate(run_id, fingerprint)
            if self.tasks.get(run_id).status != 'awaiting_setup':
                raise ValueError('SETUP_STATE_INVALID')
            self.reservations.acquire(run_id)
            with self.reservations.run_guard(run_id) as reservation:
                self.device.admit_session(allow_reconfiguration=reservation.generation == 1)
                if value['phase'] == 'loading':
                    return value
                value.update(phase='loading', confirmation=None)
                return self.repository.save(run_id, value, value['revision'])

    def confirm(self, run_id, fingerprint, acknowledged=False, source='operator_attestation'):
        if acknowledged is not True or source not in {'operator_attestation', 'simulation_fixture'}:
            raise ValueError('SETUP_EXPLICIT_CONFIRMATION_REQUIRED')
        if source == 'simulation_fixture' and self.snapshot.mode != 'simulation':
            raise ValueError('SETUP_CONFIRMATION_MODE_INVALID')
        with self.reservations.run_guard(run_id) as reservation:
            value = self.validate(run_id, fingerprint)
            if self.tasks.get(run_id).status not in {'awaiting_setup', 'ready'}:
                raise ValueError('SETUP_STATE_INVALID')
            if value.get('restart') and source != 'operator_attestation':
                raise ValueError('SETUP_EXPLICIT_CONFIRMATION_REQUIRED')
            if value['phase'] == 'confirmed':
                self.commit_confirmation(run_id)
                return value
            if value['phase'] != 'loading':
                raise ValueError('SETUP_LOADING_NOT_STARTED')
            if value.get('restart'):
                self.planner.validate_restart_locations(value['loadout'], self.read_catalogue())
                self.restart_preflight(run_id, value['restart'])
            value.update(phase='confirmed', confirmation={'source': source, 'physical_observation': False,
                **({'attempt_id': value['restart']['attempt_id']} if value.get('restart') else {}),
                'fingerprint': fingerprint, 'reservation_generation': reservation.generation,
                'run_store': reservation.run_store, 'resources': list(reservation.resources),
                'recorded_at': datetime.now(timezone.utc).isoformat()})
            result = self.repository.save(run_id, value, value['revision'])
            self.commit_confirmation(run_id)
            return result

    def recover_confirmation(self, run_id):
        """Only finish a decision already saved before the worker stopped."""
        try:
            plan = self.get(run_id)
        except KeyError:
            return self.tasks.get(run_id)
        if plan['phase'] != 'confirmed':
            return self.tasks.get(run_id)
        return self.commit_confirmation(run_id)

    def commit_confirmation(self, run_id):
        """Publish the saved operator decision without running the scheduler."""
        plan = self.confirmed_plan(run_id)
        restart = plan.get('restart')
        prefix = ()
        if restart and not self.host.batch_applied(self.tasks.get(run_id).checkpoint, tuple(restart['unit_ids'])):
            if self.resolve_prefix is None:
                raise ValueError('SETUP_DEVICE_UNSUPPORTED')
            prefix = self.resolve_prefix(run_id, plan)
        return self.state.confirm_setup(run_id, prefix)

    def start_automatic(self, run_id):
        """Advance simulation setup using its own evidence label, never a human attestation."""
        if self.snapshot.mode != 'simulation':
            return False
        plan = self.get(run_id)
        if plan.get('restart'):
            return False
        if plan['phase'] != 'confirmed':
            self.begin_loading(run_id, plan['fingerprint'])
        self.confirm(run_id, plan['fingerprint'], True, 'simulation_fixture')
        return True

    def confirmed_plan(self, run_id):
        value = self.validate(run_id, self.get(run_id)['fingerprint'])
        confirmation = value.get('confirmation')
        reservation = self.reservations.owned(run_id)
        if (value['phase'] != 'confirmed' or not confirmation
                or confirmation['fingerprint'] != value['fingerprint']
                or confirmation['run_store'] != reservation.run_store
                or confirmation['resources'] != list(reservation.resources)):
            raise ValueError('SETUP_CONFIRMATION_REQUIRED')
        return value

    def require_dispatch(self, run_id):
        if not self.enabled():
            return
        value = self.confirmed_plan(run_id)
        if not value.get('restart'):
            self.device.prepare_simulation_loading(run_id, value)

    def process_requests(self):
        for request in self.repository.pending_requests():
            try:
                if not self.enabled():
                    raise ValueError('SETUP_DEVICE_UNSUPPORTED')
                run_id = request['run_id']
                if request['action'] == 'revise':
                    with self.reservations.station_guard():
                        if request.get('fingerprint') is not None:
                            self.validate(run_id, request['fingerprint'])
                        result = self.plan(run_id, request.get('preferences'))
                elif request['action'] == 'begin':
                    result = self.begin_loading(run_id, request['fingerprint'])
                else:
                    result = self.confirm(run_id, request['fingerprint'], request.get('acknowledged', False))
            except Exception as error:
                self.repository.settle_request(request['request_id'], error=str(error),
                    result={'error_type': type(error).__name__, 'diagnostics': getattr(error, 'diagnostics', [])})
            else:
                self.repository.settle_request(request['request_id'], result=result)


class RunSetupRequestInteractor:
    def __init__(self, repository, tasks, setup_supported=True):
        self.repository, self.tasks = repository, tasks
        self.setup_supported = setup_supported

    def execute(self, request):
        from uuid import uuid4
        self.tasks.get(request.run_id)
        action = request.action.removeprefix('setup-')
        if action == 'show':
            try:record = self.repository.get(request.run_id)
            except KeyError:
                return {'run_id':request.run_id, 'supported':self.setup_supported,
                    'status':'not_generated' if self.setup_supported else 'not_applicable', 'plan':None,
                    'reason':('The loading plan has not been generated for this run.' if self.setup_supported else
                        'This driver uses preconfigured program bindings; it does not create a separate loading plan.')}
            return {**record, 'activity': self.repository.activity(request.run_id)}
        if not self.setup_supported:
            raise ValueError('SETUP_NOT_SUPPORTED')
        if action == 'status':
            result = self.repository.request(request.request_id)
            if result['run_id'] != request.run_id:
                raise ValueError('SETUP_REQUEST_NOT_FOUND')
            return result
        if action not in {'revise', 'begin', 'confirm'}:
            raise ValueError('SETUP_COMMAND_INVALID')
        if action == 'confirm' and request.setup_acknowledged is not True:
            raise ValueError('SETUP_EXPLICIT_CONFIRMATION_REQUIRED')
        if action in {'begin', 'confirm'} and (not isinstance(request.setup_fingerprint, str) or len(request.setup_fingerprint) != 64):
            raise ValueError('SETUP_PLAN_STALE')
        return self.repository.enqueue(request.request_id or str(uuid4()),
            {'run_id':request.run_id, 'action':action, 'fingerprint':request.setup_fingerprint,
             'preferences':request.setup_preferences, 'acknowledged':request.setup_acknowledged,
             'origin':request.setup_origin or 'local-cli'})


class RunSetupInspectionInteractor:
    def __init__(self, repository):
        self.repository = repository

    def get(self, run_id):
        return self.repository.get(run_id)


class RunSetupPreviewInteractor:
    """Use the same requirements and allocator as loading, without a run or reservation."""
    def __init__(self, reader: WorkspaceCatalogueReadPort | None, configuration, context, requirements, planner, host, program_check=None, *, program_catalog=None):
        self.reader, self.configuration, self.context = reader, configuration, context
        self.requirements, self.planner, self.host = requirements, planner, host
        self.program_check = program_check
        self.program_catalog = program_catalog

    def preview(self, compiled, workflow=None):
        self.configuration.verify(self.context)
        identity = self.configuration.fingerprint
        # Report the configured execution mode; this is not a hardware observation.
        mode = self.host.execution_mode
        base = {'configuration_fingerprint': identity, 'physical_observation': False,
                'execution_options': {'simulation': mode == 'simulation', 'hardware': mode == 'physical'},
                'scope': 'Declared loading and device capability checks; vendor preparation, live stock and physical outcomes remain checked at execution.'}
        if workflow is not None:
            base["workflow_simulation"] = workflow
        if self.reader is None:
            return {**base, 'status': 'unsupported', 'plan': None}
        catalogue = self.reader.execute(self.context.config_path)
        options = {"workflow_simulation": workflow} if workflow and workflow["enabled"] else {}
        checkpoint = self.host.create(compiled.plan, compiled.state, 'preview', **options)
        demands = []
        try:
            demands = self.requirements.inspect(checkpoint, processing_capabilities=catalogue.get('processing_capabilities'))
            profile = self.program_catalog.resolve(compiled.plan) if self.program_catalog else None
            plan = self.planner.plan(demands, catalogue, self.planner.initial_preferences(profile))
            if profile and profile['routes']:
                plan['routes'] = deepcopy(profile['routes'])
            result = {**base, 'status': 'available', 'plan': plan, 'requirements': demands}
            if self.program_check is not None:
                # Include the exact workspace when checking routes, even when it
                # explicitly overrides the configured moves with an empty map.
                loading = {**plan, 'workspace': profile} if profile is not None else plan
                check = self.program_check.inspect(compiled, catalogue, loading, workflow)
                result['device_check'] = check
                mode = check.get('execution_mode', mode)
                result['execution_options'] = {'simulation': mode == 'simulation', 'hardware': mode == 'physical'}
                if check['status'] != 'passed':
                    result.update(status='blocked', diagnostic='SETUP_DEVICE_PREFLIGHT_REJECTED',
                                  diagnostics=check['diagnostics'])
                    result['execution_options'] = {'simulation': False, 'hardware': False}
        except ValueError as error:
            result = {**base, 'status': 'blocked', 'plan': None, 'requirements': demands,
                      'diagnostic': str(error).split(':', 1)[0], 'message': str(error),
                      'diagnostics': getattr(error, 'diagnostics', []),
                      'execution_options': {'simulation': False, 'hardware': False}}
        self.configuration.verify(self.context)
        if self.configuration.fingerprint != identity:
            raise ValueError('HOST_CONFIGURATION_STALE')
        return result
