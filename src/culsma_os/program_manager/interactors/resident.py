"""Resident admission, inspection and execution share the existing OS Interactors."""
from uuid import uuid4
from ..models import QueueSubmission, ResidentAdmissionError, RunRequest, RunControlRequest
from culsma_os.workspace_manager.state.models import ResourceConflict
from ..repositories.queue import RunQueueRepository


class ResidentCommandInteractor:
    def __init__(self, compilation, tasks, queue: RunQueueRepository, inspector, semantics, codec, status, context, devices, configuration=None, setup_requests=None, layout=None, labware=None, setup_preview=None, supplies=None, fault_tests=None, profile_queries=None, capabilities=None, workflow_setting=None, workflow_planner=None, floor_plan=None, instrument_settings=None, station_service=None, configuration_preparation=None, workspace_state=None):
        self.compilation, self.tasks, self.queue = compilation, tasks, queue
        self.inspector, self.semantics, self.codec = inspector, semantics, codec
        self.status, self.context, self.devices, self.configuration = status, context, devices, configuration
        self.setup_requests = setup_requests
        self.layout = layout
        self.labware = labware
        self.setup_preview = setup_preview
        self.supplies = supplies
        self.fault_tests = fault_tests
        self.profile_queries = profile_queries
        self.capabilities = capabilities
        self.workflow_setting = workflow_setting
        self.workflow_planner = workflow_planner
        self.floor_plan = floor_plan
        self.instrument_settings = instrument_settings
        self.station_service = station_service
        self.configuration_preparation = configuration_preparation
        self.workspace_state = workspace_state

    def execute(self, request):
        if request.action == 'workspace-state':
            if self.workspace_state is None: raise ValueError('WORKSPACE_UPDATE_UNAVAILABLE')
            return self.workspace_state.execute(request.workspace_state_request, request.workspace_state_origin, self.require_idle_configuration)
        if request.action == 'station-service':
            if self.station_service is None: raise ValueError('STATION_SERVICE_UNAVAILABLE')
            return self.station_service.execute(request.station_service_request,self.require_idle_configuration)
        if request.action == 'instrument-settings':
            if self.instrument_settings is None:
                raise ValueError('INSTRUMENT_SETTINGS_UNAVAILABLE')
            return self.instrument_settings.execute(request.profile_request)
        if request.action == 'floor-plan':
            if self.floor_plan is None:
                raise ValueError('FLOOR_PLAN_UNAVAILABLE')
            return self.floor_plan.execute(request.floor_plan_request, self.require_idle_configuration)
        if request.action == 'workflow-simulation-setting':
            if self.workflow_setting is None:
                raise ValueError('WORKFLOW_SIMULATION_SETTING_UNAVAILABLE')
            return self.workflow_setting.update(request.workflow_enabled, request.workflow_revision)
        if request.action == 'configuration-profile':
            if self.profile_queries is None:raise ValueError('DEVICE_PROFILE_QUERY_UNAVAILABLE')
            return self.profile_queries.execute(request.profile_request)
        if request.action == 'developer-test':
            if self.fault_tests is None:
                raise ValueError('DEVELOPER_TEST_UNAVAILABLE')
            return self.fault_tests.execute(request.developer_scenario)
        if request.action in {'supply-show','supply-replace','supply-status'}:
            if self.supplies is None:raise ValueError('SUPPLY_REPLACEMENT_UNSUPPORTED')
            return self.supplies.execute(request.action.removeprefix('supply-'),request.supply_change or {},request.supply_origin,self.require_idle_configuration)
        if request.action in {'labware-catalogue', 'labware-prepare'}:
            if self.labware is None:
                raise ValueError('LABWARE_EDITOR_UNAVAILABLE')
            self.require_idle_configuration()
            return self.labware.execute(request)
        if request.action.startswith('setup-'):
            self.require_run(request.run_id)
            return self.setup_requests.execute(request)
        if request.action in {'configuration-status','activation-status'}:
            return self.configuration.describe(self.status,request.request_id if request.action=='activation-status' else None)
        if request.action == 'configure':
            previous,_ = self.configuration.previous_request(request,self.context)
            if previous is not None:
                return self.configuration.public_receipt(previous)
            self.require_idle_configuration()
            return self.configuration.request(request,self.context,self.status,self.configuration_preparation)
        if request.action == 'host-status':
            value = self.status.snapshot()
            if self.workflow_setting is not None:
                value['workflow_simulation'] = self.workflow_setting.status()
            return {**value, 'capabilities': self.capabilities.describe()} if self.capabilities else value
        if request.action == 'layout-status' and self.layout is not None:
            layout = self.layout.execute()
            if self.floor_plan is not None:
                plan = self.floor_plan.applied()
                if plan is not None:
                    layout['floor_plan'] = plan
            return layout
        if request.action == 'device-status':
            return self.devices.execute()
        if request.action == 'shutdown':
            self.status.request_stop()
            return {'accepted': True, 'status': 'stopping'}
        if request.action == 'runs':
            return {'runs': [self.describe(entry.run_id) for entry in self.queue.entries()]}
        if request.action == 'run-evidence':
            self.require_run(request.run_id)
            return self.inspector.execute(RunControlRequest('evidence', request.run_id, self.context))
        if request.action == 'status':
            self.require_run(request.run_id)
            result = self.inspector.execute(RunControlRequest('status', request.run_id, self.context))
            result['pending_controls'] = list(self.queue.pending_controls(request.run_id))
            return result
        if request.action == 'control-status':
            self.require_run(request.run_id)
            try:
                command = self.queue.control(request.request_id)
            except KeyError as error:
                raise ValueError('HOST_CONTROL_NOT_FOUND') from error
            if command['run_id'] != request.run_id:
                raise ValueError('HOST_CONTROL_NOT_FOUND')
            return command
        self.status.require_admission()
        if request.action == 'preview':
            if self.setup_preview is None:
                raise ValueError('SETUP_PREVIEW_UNAVAILABLE')
            compiled = self.compile(request)
            workflow = self.simulation_plan(request, compiled.plan)
            self.validate_routes(compiled.plan, workflow)
            if self.workflow_setting is None:
                return self.setup_preview.preview(compiled)
            return self.setup_preview.preview(compiled, workflow)
        if request.action in {'submit','start','prepare'}:
            if self.station_service: self.station_service.require_settled()
            if self.supplies:self.supplies.require_settled()
            return self.submit(request)
        if request.action in {'pause', 'resume', 'cancel'}:
            if request.action == 'resume' and self.station_service: self.station_service.require_settled()
            self.require_run(request.run_id)
            return self.queue.add_control(request.request_id or str(uuid4()), request.run_id, request.action)
        raise ValueError('HOST_COMMAND_UNSUPPORTED')

    def require_idle_configuration(self):
        if self.station_service: self.station_service.require_settled()
        state = self.status.snapshot()
        if state['status'] not in {'ready','failed'}:
            raise ValueError('HOST_RECONFIGURING' if state['status']=='reconfiguring' else 'HOST_NOT_READY')
        if self.queue.head() is not None or self.queue.pending_controls():
            raise ValueError('HOST_CONFIGURATION_BUSY')
        report = self.devices.execute()
        resources = report['resources']
        if (resources.get('local_accounting') != 'recorded' or resources.get('station_accounting') != 'recorded'
                or any(resources.get(key) for key in ['locks','permits','station_reservations','station_locks'])
                or any(device['unresolved_operations'] or device['positions']['status']=='unknown' for device in report['devices'])):
            raise ValueError('HOST_CONFIGURATION_RESOURCES_UNRESOLVED')

    def require_run(self, run_id):
        if not run_id or not self.queue.contains(run_id):
            raise ValueError('HOST_RUN_NOT_FOUND')

    def describe(self, run_id):
        record = self.tasks.get(run_id)
        return {key: getattr(record, key) for key in ('run_id', 'status', 'revision', 'error', 'body_outcome', 'body_error')}

    def compile(self, request):
        if request.source is None:
            raise ValueError('HOST_SOURCE_REQUIRED')
        compiled = self.compilation.compile([request.source], request.material_state, request.library_roots)
        diagnostics = [*compiled.semantic.diagnostics, *compiled.typed.diagnostics, *compiled.plan.diagnostics]
        errors = [d for d in diagnostics if d.severity == 'error']
        if errors:
            raise ResidentAdmissionError('PROGRAM_DIAGNOSTICS_REJECTED', (d.to_dict() for d in errors))
        return compiled

    def simulation_plan(self, request, plan):
        if self.workflow_setting is None:
            return None
        setting = self.workflow_setting.status()
        # Manual submits keep the strict path. The console starts simulations explicitly.
        enabled = setting["enabled"] and request.action in {"preview", "start", "prepare"}
        return {"enabled": enabled, "mode": "simulation", "revision": setting["revision"],
                "driver": self.context.driver_name,
                "routes": self.workflow_planner.plan(plan, enabled)}

    def validate_routes(self, plan, workflow):
        routes = workflow["routes"] if workflow is not None else {}
        errors = [d for d in self.semantics.validate_plan(plan, routes) if d.severity == 'error']
        if errors:
            raise ResidentAdmissionError('HOST_PLAN_UNSUPPORTED', (d.to_dict() for d in errors))

    def submit(self, request):
        if request.action == 'prepare' and not getattr(self.setup_requests, 'setup_supported', False):
            raise ValueError('SETUP_PREPARATION_UNSUPPORTED')
        compiled = self.compile(request)
        identity = ((compiled.plan,compiled.state,request.configuration_fingerprint) if request.configuration_fingerprint is not None
                    else (compiled.plan,compiled.state))
        startup = 'automatic' if request.action == 'start' else 'manual'
        if startup == 'automatic' or request.action == 'prepare':
            identity = (identity, 'prepare' if request.action == 'prepare' else startup)
        if request.workflow_revision is not None:
            identity = (identity, 'workflow_revision', request.workflow_revision)
        submission = QueueSubmission(request.request_id or str(uuid4()),
            self.codec.fingerprint(identity), str(request.source.resolve()), startup)
        previous = self.queue.submission(submission.request_id)
        if previous is not None:
            if previous.fingerprint != submission.fingerprint or previous.source != submission.source:
                raise ValueError('HOST_SUBMISSION_ID_CONFLICT')
            return {**self.describe(previous.run_id), 'request_id': previous.request_id, 'accepted': True}
        if request.configuration_fingerprint is not None and request.configuration_fingerprint != self.configuration.fingerprint:
            raise ValueError('HOST_CONFIGURATION_STALE')
        workflow = self.simulation_plan(request, compiled.plan)
        if request.workflow_revision is not None and (workflow is None or request.workflow_revision != workflow["revision"]):
            raise ValueError("WORKFLOW_SIMULATION_SETTING_STALE")
        self.validate_routes(compiled.plan, workflow)
        options = {'setup_required': True} if request.action == 'prepare' else {}
        run_id = self.tasks.submit(RunRequest(compiled.plan, compiled.state,
            workflow_simulation=workflow if workflow and workflow["enabled"] else None), submission, **options)
        return {**self.describe(run_id), 'request_id': submission.request_id, 'accepted': True}

    def close(self):
        if self.station_service is not None:
            self.station_service.close()
        if self.supplies:
            self.supplies.repository.connection.close()
            self.supplies.guard.close()
        self.inspector.close()


class ResidentWorkerInteractor:
    def __init__(self, application, queue: RunQueueRepository, connection, status):
        self.application, self.queue, self.connection, self.status = application, queue, connection, status
        self.admitted = set()

    def run(self):
        try:
            self.application.client.start()
            self.status.mark_ready()
            while not self.status.worker_should_stop():
                self.tick()
                self.status.stop_requested.wait(self.status.poll_interval)
            head = self.queue.head()
            if head is not None and head.run_id in self.admitted:
                self.application.client.pause_run(head.run_id)
        finally:
            try:
                self.application.close()
            except BaseException:
                self.status.cleanup_failed = True
                raise
            finally:
                self.connection.close()

    def process_controls(self):
        for command in self.queue.pending_controls():
            run_id, action = command['run_id'], command['action']
            try:
                if action == 'resume':
                    head = self.queue.head()
                    if (head is not None and head.run_id == run_id
                            and self.application.client.get_run(run_id).status != 'awaiting_setup'):
                        self.ensure_owned(run_id)
                    self.application.client.resume_run(run_id)
                elif action == 'pause':
                    self.application.client.pause_run(run_id)
                elif action == 'cancel':
                    self.application.client.cancel_run(run_id)
                else:
                    raise ValueError('HOST_CONTROL_UNSUPPORTED')
            except Exception as error:
                self.queue.settle_control(command['request_id'], str(error))
            else:
                self.queue.settle_control(command['request_id'])

    def ensure_owned(self, run_id):
        if run_id not in self.admitted:
            self.application.client.take_over_run(run_id)
            self.admitted.add(run_id)

    def tick(self):
        if self.status.activation_pending:
            return
        setup = self.application.client.tasks.setup
        if setup is not None:
            setup.process_requests()
        self.process_controls()
        if self.status.worker_should_stop():
            return
        head = self.queue.head()
        if head is None:
            self.status.note_blocked(None, None)
            return
        record = self.application.client.get_run(head.run_id)
        if setup is not None and setup.enabled() and record.body_outcome is None:
            try:
                setup.get(head.run_id)
            except KeyError:
                try:
                    setup.plan(head.run_id)
                except Exception as error:
                    if head.startup == 'automatic':
                        setup.state.mark_failed(head.run_id, str(error))
                    else:
                        self.status.note_blocked(head.run_id, str(error))
                        return
            record = self.application.client.get_run(head.run_id)
            if head.startup == 'automatic' and record.status == 'awaiting_setup':
                try:
                    setup.start_automatic(head.run_id)
                except Exception as error:
                    setup.state.mark_failed(head.run_id, str(error))
                record = self.application.client.get_run(head.run_id)
            if record.status == 'awaiting_setup':
                self.status.note_blocked(head.run_id, record.error or 'awaiting_setup')
                return
        if record.status == 'awaiting_setup':
            self.status.note_blocked(head.run_id, 'SETUP_DEVICE_UNSUPPORTED')
            return
        if record.status == 'paused':
            self.status.note_blocked(head.run_id, 'paused')
            return
        try:
            self.ensure_owned(head.run_id)
            record = self.application.client.advance_run(head.run_id)
        except ResourceConflict as error:
            self.status.note_blocked(head.run_id, str(error))
            return
        self.status.note_blocked(head.run_id if record.status in {'paused','needs_reconciliation'} else None,
                                 record.error or record.status if record.status in {'paused','needs_reconciliation'} else None)
