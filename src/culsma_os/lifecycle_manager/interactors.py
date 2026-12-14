from .repository import HostLeaseRepository, ResidentConfigurationRepository

class LifecycleInteractor:

    def __init__(
        self, tasks, runs, operations, recovery, state, device, evidence, device_id, conditions=None, finalization=None,
        *, execution_strategy, external_simulation=False
    ):
        self.tasks = tasks
        self.runs = runs
        self.operations = operations
        self.execution_strategy = execution_strategy
        self.external_simulation = external_simulation
        self.recovery = recovery
        self.state = state
        self.device = device
        self.evidence = evidence
        self.device_id = device_id
        self.ready = False
        self.conditions = conditions
        self.finalization = finalization
        self.reservations = operations.resource.reservations

    def start_and_reconcile(self):
        if self.ready:
            return ()
        self.operations.resource.system_state.restore(self.device_id, self.reservations)
        self.device.restore_consumables(self.device_id, self.evidence)
        decisions = self.recovery.reconcile_unfinished_runs()
        self.state.publish_pending_events()
        self.ready = True
        return decisions

    def require_run_mode(self, record):
        if not record.simulation_only:
            return
        snapshot = self.device.configured_snapshot
        if getattr(snapshot, 'mode', None) != 'simulation':
            raise ValueError('RUN_SIMULATION_MODE_REQUIRED')
        if not self.external_simulation:
            raise ValueError('EXTERNAL_SIMULATION_DISABLED')
        if snapshot.execution_identity(self.reservations.station_id) != record.simulation_station:
            raise ValueError('EXTERNAL_STATION_CHANGED')

    def advance_once(self, run_id):
        if not self.ready:
            raise ValueError("OS_NOT_STARTED")
        self.state.publish_pending_events()
        self.require_run_mode(self.tasks.get(run_id))
        if self.evidence.cancellation_requested(run_id):
            return self.finish_terminal(self.tasks.get(run_id))
        record = self.execution_strategy.execute(run_id)
        if record.status not in {"ready", "waiting"}:
            return self.finish_terminal(record)
        return record

    def run_until_settled(self, run_id):
        if not self.ready:
            raise ValueError("OS_NOT_STARTED")
        for _ in range(10000):
            before = self.tasks.get(run_id)
            record = self.advance_once(run_id)
            if record.status not in {"ready", "waiting"} or record.revision == before.revision:
                return record
        raise RuntimeError("OS_LIFECYCLE_GUARD")

    def stop_and_reconcile(self):
        self.ready = False


    def finish_terminal(self, record):
        result = self.finalization.finalize(record.run_id)
        self.state.publish_pending_events()
        return result

    def take_over_run(self, run_id):
        from culsma_os.recovery_manager.models import RecoveryDecision
        record = self.tasks.get(run_id)
        self.require_run_mode(record)
        owner = self.reservations.get(run_id)
        if owner is not None and owner.status == "released":
            self.finalization.finalize(run_id)
            return RecoveryDecision(run_id, "unchanged", "RUN_ALREADY_RELEASED")
        if owner is None and record.body_outcome is not None:
            self.finalization.finalize(run_id)
            return RecoveryDecision(run_id, "unchanged", "NO_ACTIVE_RESERVATION")
        if owner is not None:
            self.device.require_session_configuration()
        if owner is None:
            self.reservations.acquire(run_id)
        elif owner.owner_id != self.reservations.owner_id:
            self.reservations.take_over(run_id)
        with self.reservations.run_guard(run_id):
            self.device.admit_session(allow_reconfiguration=owner is None)
            return self.recovery.reconcile(run_id)

    def pause_run(self, run_id):
        return self.tasks.pause_dispatch(run_id)

    def resume_run(self, run_id):
        record = self.tasks.get(run_id)
        if record.body_outcome is not None or record.status in {"completed", "failed", "cancelled"}:
            return self.finalization.finalize(run_id)
        if self.reservations.get(run_id) is None:
            return self.tasks.resume_dispatch(run_id)
        with self.reservations.run_guard(run_id):
            return self.tasks.resume_dispatch(run_id)

    def cancel_run(self, run_id):
        from culsma_os.scheduler.access.occupancy import ResourceConflict
        current = self.tasks.get(run_id)
        if current.status in ('completed', 'failed', 'cancelled'):
            return current
        self.evidence.request_cancellation(run_id)
        record = self.tasks.request_cancel(run_id)
        try:
            owner = self.reservations.get(run_id) if self.reservations else None
            if owner is not None and owner.status == 'active' and owner.owner_id != self.reservations.owner_id:
                self.device.require_session_configuration()
                self.reservations.take_over(run_id)
            return self.finish_terminal(record)
        except ResourceConflict:
            return record


class RunFinalizationInteractor:
    """One idempotent completion path for normal execution and crash recovery."""

    def __init__(self, tasks, state, safety, reservations, conditions, resource, evidence):
        self.tasks, self.state, self.safety = tasks, state, safety
        self.reservations, self.conditions = reservations, conditions
        self.resource, self.evidence = resource, evidence
        self.cancellation = None

    def finalize(self, run_id):
        record = self.tasks.get(run_id)
        if (record.status == 'needs_reconciliation' and self.cancellation is not None
                and self.cancellation.stopped_fault_requires_cancellation(run_id)):
            self.evidence.request_cancellation(run_id)
            record = self.tasks.request_cancel(run_id)
        if record.status in {"completed", "failed", "cancelled"}:
            return record
        if record.body_outcome is None and record.status != "cancel_requested" and not self.evidence.cancellation_requested(run_id):
            return record
        owner = self.reservations.get(run_id) if self.reservations else None
        if owner is not None and owner.status == "active":
            if owner.owner_id != self.reservations.owner_id:
                return record
            with self.reservations.run_guard(run_id):
                return self.finalize_owned(run_id, owner)
        return self.finalize_owned(run_id, owner)

    def finalize_owned(self, run_id, owner):
        self.safety.repair_system_effects(run_id)
        from culsma_os.program_manager.models import RunFinalizationProof
        record = self.tasks.get(run_id)
        if self.evidence.cancellation_requested(run_id) and self.cancellation is not None:
            try:
                self.cancellation.reconcile(run_id)
            except Exception as error:
                return self.state.mark_reconciliation_required(run_id, f'CANCELLATION_PENDING: {error}')
            if self.safety.effects_release_proof(run_id) is not None:
                record = self.state.begin_cancelled_finalization(run_id)
        if record.body_outcome is None and (record.status == "cancel_requested" or self.evidence.cancellation_requested(run_id)):
            if self.safety.effects_release_proof(run_id) is None:
                return record  # An in-flight action may still return and settle normally.
            record = self.state.begin_finalization(run_id, outcome="cancelled")
        proof = self.safety.effects_release_proof(run_id)
        if proof is None:
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_EVIDENCE_INCOMPLETE")
        if owner is not None and owner.status == "active":
            try:
                if self.conditions is not None:
                    self.conditions.finish(run_id)
            except Exception as error:
                return self.state.mark_reconciliation_required(run_id, f"PROCESSING_CONDITION_RELEASE_PENDING: {error}")
            self.settle_run(run_id)
            if self.has_unsettled_permits(run_id):
                return self.state.mark_reconciliation_required(run_id, "FINALIZATION_PERMITS_UNSETTLED")
            if not self.reservations.finish(run_id):
                return self.state.mark_reconciliation_required(run_id, "FINALIZATION_RELEASE_UNCONFIRMED")
        elif owner is None and (proof["evidence_ids"] or (self.conditions and self.conditions.activations(run_id))):
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_RESERVATION_MISSING")
        # A released reservation is a durable fact, not permission to reacquire or
        # redispatch. Revalidate its evidence through the owning public boundary.
        release = self.reservations.release_confirmation(run_id) if owner is not None else None
        if owner is not None and release is None:
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_RELEASE_UNCONFIRMED")
        if owner is not None and owner.status == "released":
            self.settle_run(run_id)
        if self.has_unsettled_permits(run_id):
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_PERMITS_UNSETTLED")
        verified = self.safety.release_proof(run_id)
        if verified is None:
            return self.state.mark_reconciliation_required(run_id, "FINALIZATION_EVIDENCE_INCOMPLETE")
        record = self.tasks.get(run_id)
        confirmation = RunFinalizationProof(run_id, record.revision, record.body_outcome,
            tuple(verified["evidence_ids"]), release)
        return self.state.complete_finalization(run_id, confirmation)

    def settle_run(self, run_id):
        """Release permits only after the station has reconciled the attempt."""
        for attempt in self.evidence.attempts_for_run(run_id):
            receipt = self.evidence.find_evidence(attempt.effect_id)
            stop = self.evidence.find_stop(attempt.attempt_id)
            self.resource.system_state.reconcile_consumption(attempt, receipt, stop)
            if stop is not None:
                self.resource.settle_stop(attempt, stop)
            if receipt is not None:
                self.resource.settle(attempt.attempt_id, receipt)

    def has_unsettled_permits(self, run_id):
        for attempt_id in self.resource.active_attempts():
            attempt = self.evidence.find_attempt_by_id(attempt_id)
            if attempt is None or attempt.run_id == run_id:
                return True
        return False


class HostOwnershipInteractor:
    def __init__(self, lease_factory):
        self.lease_factory = lease_factory

    def embedded(self, context):
        from contextlib import contextmanager
        @contextmanager
        def guard():
            lease = self.lease_factory.build(context)
            lease.acquire()
            try:
                yield
            finally:
                lease.close()
        return guard()


class ResidentStatusInteractor:
    def __init__(self, poll_interval=0.05):
        from threading import Event, RLock
        if poll_interval <= 0:
            raise ValueError('HOST_POLL_INTERVAL_INVALID')
        self.poll_interval = poll_interval
        self.stop_requested = Event()
        self.lock = RLock()
        self.ready = False
        self.error = None
        self.blocked_run = None
        self.blocked_reason = None
        self.rebuild_requested = Event()
        self.rebuild_id = None
        self.activation_pending = False
        self.cleanup_failed = False
        self.device_snapshot = None

    def request_rebuild(self, request_id):
        with self.lock:
            if self.rebuild_requested.is_set():
                raise ValueError('HOST_RECONFIGURING')
            self.ready = False
            self.error = None
            self.rebuild_id = request_id
            self.activation_pending = True
            self.cleanup_failed = False
            self.rebuild_requested.set()

    def worker_should_stop(self):
        return self.stop_requested.is_set() or self.rebuild_requested.is_set()

    def mark_ready(self, device_snapshot=None):
        with self.lock:
            self.device_snapshot = device_snapshot
            self.ready = True

    def current_device(self):
        """Expose the worker's immutable description only after activation commits."""
        with self.lock:
            if self.ready and not self.activation_pending:
                return self.device_snapshot
            return None

    def mark_failed(self, error):
        with self.lock:
            self.error = str(error) or type(error).__name__

    def note_blocked(self, run_id, reason):
        with self.lock:
            self.blocked_run, self.blocked_reason = run_id, reason

    def request_stop(self):
        self.stop_requested.set()

    def require_admission(self):
        with self.lock:
            if self.stop_requested.is_set():
                raise ValueError('HOST_STOPPING')
            if self.rebuild_requested.is_set() or self.activation_pending:
                raise ValueError('HOST_RECONFIGURING')
            if self.error:
                raise ValueError('HOST_WORKER_FAILED')
            if not self.ready:
                raise ValueError('HOST_NOT_READY')

    def snapshot(self):
        with self.lock:
            return {'status': 'failed' if self.error else 'stopping' if self.stop_requested.is_set() else 'reconfiguring' if self.rebuild_requested.is_set() or self.activation_pending else 'ready' if self.ready else 'starting',
                    'worker_error': self.error, 'blocked_run': self.blocked_run, 'blocked_reason': self.blocked_reason}


class ResidentHostInteractor:
    """Own the resident lifetime; adapters never decide run admission or recovery."""
    def __init__(self, settings, status, lease: HostLeaseRepository, commands, listener, worker_factory, configuration, command_factory=None):
        self.settings, self.status, self.lease = settings, status, lease
        self.commands, self.listener, self.worker_factory = commands, listener, worker_factory
        self.configuration, self.command_factory = configuration, command_factory
        self.previous_settings = None

    def request_stop(self, *args):
        self.status.request_stop()

    def serve(self):
        from threading import Thread
        worker = None
        try:
            self.lease.acquire()
            self.configuration.bind(self.settings.context)
            self.listener.open()
            worker = Thread(target=self.execute_worker, name='culsma-os-execution', daemon=False)
            worker.start()
            while not self.status.stop_requested.is_set() or worker.is_alive():
                if (self.configuration.in_flight and self.status.error and not worker.is_alive()
                        and not self.status.stop_requested.is_set()):
                    if self.restore_previous_configuration():
                        worker = Thread(target=self.execute_worker, name='culsma-os-execution', daemon=False)
                        worker.start()
                if self.status.rebuild_requested.is_set() and not worker.is_alive() and not self.status.stop_requested.is_set():
                    if self.rebuild_worker():
                        worker = Thread(target=self.execute_worker,name='culsma-os-execution',daemon=False)
                        worker.start()
                self.configuration.observe(self.status)
                self.listener.handle_one()
        except KeyboardInterrupt:
            self.request_stop()
        finally:
            self.request_stop()
            if worker is not None:
                worker.join()
            self.listener.close()
            self.commands.close()
            self.configuration.close()
            self.lease.close()

    def rebuild_worker(self):
        from dataclasses import replace
        request_id = self.status.rebuild_id
        if self.status.snapshot()['worker_error']:
            self.configuration.fail_rebuild(request_id)
            self.status.rebuild_requested.clear()
            self.status.activation_pending = False
            return False
        try:
            self.previous_settings = self.settings
            context = self.configuration.apply(request_id,self.settings.context)
            self.settings = replace(self.settings,context=context)
            commands = self.command_factory.build(context,self.status,self.configuration)
        except Exception as error:
            self.status.rebuild_requested.clear()
            self.status.mark_failed(error)
            return self.restore_previous_configuration()
        self.commands.close()
        self.commands, self.listener.commands = commands, commands
        self.status.rebuild_requested.clear()
        return True

    def restore_previous_configuration(self):
        """A failed candidate never becomes the durable startup configuration."""
        request_id = self.configuration.in_flight or self.status.rebuild_id
        self.configuration.fail_rebuild(request_id)
        self.status.activation_pending = False
        if self.previous_settings is None or self.status.cleanup_failed:
            return False
        self.commands.close()
        self.settings = self.previous_settings
        self.previous_settings = None
        self.commands = self.command_factory.build(self.settings.context, self.status, self.configuration)
        self.listener.commands = self.commands
        self.status.error = None
        self.status.ready = False
        return True

    def execute_worker(self):
        try:
            self.configuration.verify(self.settings.context)
            self.worker_factory.build(self.settings.context, self.status).run()
        except BaseException as error:
            self.status.mark_failed(error)


class ResidentConfigurationInteractor:
    def __init__(self, repository: ResidentConfigurationRepository, connection):
        self.repository, self.connection = repository, connection
        self.fingerprint = None
        self.base_fingerprint = None
        self.in_flight = None
        self.candidate = None
        self.repository.initialize_activation()

    def restore(self, context):
        from dataclasses import replace
        from pathlib import Path
        active = self.repository.active()
        self.base_fingerprint = self.calculate_fingerprint(context)
        if active is None:
            return context
        if self.base_fingerprint not in {active['base_fingerprint'],active['fingerprint']}:
            raise ValueError('HOST_CONFIGURATION_MISMATCH')
        self.base_fingerprint = active['base_fingerprint']
        restored = replace(context,config_path=Path(active['config_path']))
        if self.calculate_fingerprint(restored) != active['fingerprint']:
            raise ValueError('HOST_CONFIGURATION_SNAPSHOT_CHANGED')
        return restored

    def describe(self, status, request_id=None):
        active = self.repository.active()
        return {'host':status.snapshot(),'active':{
            'fingerprint':self.fingerprint,
            'origin':({key:active[key] for key in ['draft_id','revision','title','configuration_fingerprint']} if active else None)},
            'receipt':self.public_receipt(self.repository.receipt(request_id))}

    def public_receipt(self, receipt):
        if receipt is None:
            return None
        return {key:receipt.get(key) for key in ['request_id','status','error','draft_id','revision','title','configuration_fingerprint']}

    def previous_request(self, request, context):
        import hashlib
        import json
        body = {'configuration':request.configuration,'origin':request.configuration_origin,
                'expected':request.configuration_fingerprint,'driver':request.driver}
        try:
            fingerprint = hashlib.sha256(json.dumps(body,sort_keys=True,allow_nan=False).encode()).hexdigest()
        except (ValueError,TypeError):
            raise ValueError('HOST_CONFIGURATION_INVALID') from None
        if not isinstance(request.request_id,str) or not request.request_id:
            raise ValueError('HOST_CONFIGURATION_INVALID')
        origin = request.configuration_origin
        if (not isinstance(request.configuration,dict) or not isinstance(origin,dict)
                or set(origin) != {'draft_id','revision','fingerprint','title'}
                or type(origin['revision']) is not int or origin['revision'] < 1
                or any(not isinstance(origin[key],str) or not origin[key] for key in ['draft_id','fingerprint','title'])):
            raise ValueError('HOST_CONFIGURATION_INVALID')
        encoded = json.dumps(request.configuration,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        if len(encoded)>1024 * 1024 or hashlib.sha256(encoded).hexdigest()!=origin['fingerprint']:
            raise ValueError('HOST_CONFIGURATION_INVALID')
        previous = self.repository.receipt(request.request_id)
        if previous is not None and previous['request_fingerprint'] != fingerprint:
            raise ValueError('HOST_CONFIGURATION_REQUEST_CONFLICT')
        return previous,fingerprint

    def request(self, request, context, status, preparation=None):
        import re
        if (not isinstance(request.request_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.request_id) is None
                or not isinstance(request.configuration,dict) or not isinstance(request.configuration_origin,dict)
                or set(request.configuration_origin) != {'draft_id','revision','fingerprint','title'}):
            raise ValueError('HOST_CONFIGURATION_INVALID')
        previous,fingerprint = self.previous_request(request,context)
        if previous is not None:
            return self.public_receipt(previous)
        if request.driver != context.driver_name:
            raise ValueError('HOST_CONFIGURATION_DRIVER_CHANGE_UNSUPPORTED')
        if request.configuration_fingerprint != self.fingerprint:
            raise ValueError('HOST_CONFIGURATION_STALE')
        path = self.repository.snapshot(context.database_path.parent/'configurations',request.configuration)
        if preparation is not None:
            preparation.validate(path, context.config_path)
        origin = request.configuration_origin
        record = {'config_path':str(path.resolve()),'base_fingerprint':self.base_fingerprint or self.fingerprint,
                  'expected_fingerprint':self.fingerprint,'driver':request.driver,'draft_id':origin['draft_id'],
                  'revision':origin['revision'],'title':origin['title'],'configuration_fingerprint':origin['fingerprint']}
        result = self.repository.prepare(request.request_id,fingerprint,record)
        status.request_rebuild(request.request_id)
        return self.public_receipt(result)

    def apply(self, request_id, context):
        from dataclasses import replace
        from pathlib import Path
        record = self.repository.receipt(request_id)
        target = replace(context,config_path=Path(record['config_path']), execution_selection=None)
        active = {key:record[key] for key in ['config_path','base_fingerprint','driver','draft_id','revision','title','configuration_fingerprint']}
        active['fingerprint'] = self.calculate_fingerprint(target)
        self.repository.starting(request_id)
        self.candidate = active
        self.in_flight = request_id
        return target

    def fail_rebuild(self, request_id):
        self.repository.settle(request_id,'failed','HOST_CONFIGURATION_START_FAILED')
        self.in_flight = None
        self.candidate = None

    def observe(self, status):
        if self.in_flight is None:
            return
        if status.ready and not status.error:
            record = self.repository.receipt(self.in_flight)
            self.repository.activate(self.in_flight, self.candidate, record['expected_fingerprint'])
            self.fingerprint = self.candidate['fingerprint']
            self.in_flight = None
            self.candidate = None
            status.activation_pending = False

    def calculate_fingerprint(self, context):
        import hashlib
        import json
        from culsma_os.system.state.storage import StationPathInteractor
        paths = StationPathInteractor()
        station_root = paths.station_root(context)
        value = {'driver': context.driver_name,
                 'config': context.config_path.read_text() if context.config_path else None,
                 'config_path': str(context.config_path.resolve()) if context.config_path else None,
                 'station': paths.station_id(context),
                 'station_root': str(station_root.resolve())}
        if context.execution_selection is not None:
            value['execution_selection'] = context.execution_selection.as_record()
        if context.workspace_config_path is not None:
            value['workspace_catalog'] = context.workspace_config_path.read_text()
            value['workspace_catalog_path'] = str(context.workspace_config_path.resolve())
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def bind(self, context):
        self.fingerprint = self.calculate_fingerprint(context)
        self.repository.bind(self.fingerprint)
        self.repository.interrupt_pending()

    def verify(self, context):
        expected = self.candidate['fingerprint'] if self.candidate is not None else self.fingerprint
        if self.calculate_fingerprint(context) != expected:
            raise ValueError('HOST_CONFIGURATION_MISMATCH')

    def close(self):
        self.connection.close()


class ConfigurationPreparationInteractor:
    """Check a candidate against durable stock before stopping the current worker."""
    def __init__(self, snapshot_reader, state_for_configuration):
        self.snapshot_reader = snapshot_reader
        self.state_for_configuration = state_for_configuration

    def validate(self, path, previous_path=None):
        if self.snapshot_reader is None:
            return
        candidate = self.snapshot_reader.execute(path)
        target = self.state_for_configuration(path)
        counts = target.stock(candidate)
        consumption = {name: row['current_load_consumed'] for name, row in counts.items()
                       if row.get('current_load_consumed') is not None}
        invalid = [name for name, count in consumption.items()
                   if not 0 <= count <= counts[name]['loaded_capacity']]
        if invalid:
            raise ValueError('CONFIGURATION_CONSUMABLE_HISTORY_CONFLICT: ' + ', '.join(invalid))
        validate = getattr(self.snapshot_reader, 'validate_stock_transition', None)
        if validate is not None:
            if previous_path is not None and self.state_for_configuration(previous_path).system_id != target.system_id:
                previous_path = None
            validate(path, previous_path, consumption)


class HostLeasePathInteractor:
    def paths(self, context, socket_path=None):
        from pathlib import Path
        from culsma_os.system.state.storage import StationPathInteractor
        paths = [Path(str(context.database_path.resolve()) + '.host.lock'),
                 StationPathInteractor().host_lock_path(context)]
        if socket_path is not None:
            paths.append(Path(str(socket_path.resolve()) + '.host.lock'))
        return tuple(paths)


from culsma_os.auth.interactors import AuthorizedInteractor


class ConsoleActivationInteractor(AuthorizedInteractor):
    required_capability = 'configuration:activate'

    def __init__(self, tokens, drafts, resident):
        super().__init__(tokens)
        self.drafts, self.resident = drafts, resident

    def perform(self, request):
        import re
        from .models import ConsoleActivationRequest
        from culsma_os.device_manager.configuration.models import ConfigurationError
        if not isinstance(request,ConsoleActivationRequest):
            raise ConfigurationError('CONFIGURATION_ACTIVATION_REQUEST_INVALID')
        if request.action == 'status':
            if any(value is not None for value in [request.draft_id,request.revision,request.expected_fingerprint]):
                raise ConfigurationError('CONFIGURATION_ACTIVATION_REQUEST_INVALID')
            payload = {'action':'configuration-status'}
            if request.request_id is not None:
                if not isinstance(request.request_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.request_id) is None:
                    raise ConfigurationError('CONFIGURATION_ACTIVATION_REQUEST_INVALID')
                payload['request_id'] = request.request_id
                payload['action'] = 'activation-status'
        elif request.action == 'apply':
            if (not isinstance(request.request_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.request_id) is None
                    or not isinstance(request.expected_fingerprint,str) or re.fullmatch(r'[a-f0-9]{64}',request.expected_fingerprint) is None):
                raise ConfigurationError('CONFIGURATION_ACTIVATION_REQUEST_INVALID')
            draft = self.drafts.validated(request.draft_id,request.revision)
            payload = {'action':'configure','request_id':request.request_id,'configuration_fingerprint':request.expected_fingerprint,
                       'configuration':draft['configuration'],'driver':draft['driver'],
                       'configuration_origin':{key:draft[key] for key in ['draft_id','revision','fingerprint','title']}}
        else:
            raise ConfigurationError('CONFIGURATION_ACTIVATION_REQUEST_INVALID')
        try:
            result = self.resident.execute(payload)
        except OSError as error:
            raise ConfigurationError('CONFIGURATION_HOST_RESPONSE_UNAVAILABLE','unavailable') from error
        except ValueError as error:
            code = str(error)
            if re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}',code) is None:
                code = 'CONFIGURATION_HOST_REJECTED'
            raise ConfigurationError(code,'conflict') from error
        if not isinstance(result,dict):
            raise ConfigurationError('CONFIGURATION_HOST_RESPONSE_INVALID','bad_response')
        return result


from culsma_os.auth.interactors import AuthorizedInteractor


class StationSelectionInteractor(AuthorizedInteractor):
    """Select a startup profile without stopping, rebinding or replaying a resident."""
    required_capability = 'configuration:activate'

    def __init__(self, tokens, repository, connected_profile, observation=None):
        super().__init__(tokens)
        self.repository, self.connected_profile, self.observation = repository, connected_profile, observation

    def perform(self, request):
        from .models import StationSelectionRequest, StationSelectionError
        if not isinstance(request,StationSelectionRequest) or request.action not in {'status','select'}:
            raise StationSelectionError('STATION_SELECTION_REQUEST_INVALID')
        profiles=self.repository.profiles()
        if request.action=='status':
            if request.profile_id is not None or request.expected_selected_profile is not None:
                raise StationSelectionError('STATION_SELECTION_REQUEST_INVALID')
        else:
            if not isinstance(request.profile_id,str) or not isinstance(request.expected_selected_profile,str):
                raise StationSelectionError('STATION_SELECTION_REQUEST_INVALID')
            target=next((row for row in profiles if row['id']==request.profile_id),None)
            if target is None:
                raise StationSelectionError('STATION_PROFILE_NOT_FOUND','not_found')
            if not target['available']:
                raise StationSelectionError('STATION_PROFILE_NOT_INSTALLED','unavailable')
            self.repository.select(request.profile_id,request.expected_selected_profile)
        selected=self.repository.read()
        changed=selected!=self.connected_profile
        return {'schema':'culsma_station_selection_v1','profiles':profiles,
                'connected_profile':self.connected_profile,'selected_profile':selected,
                'activation':'next_app_start','restart_required':changed,'mcp_reconnect_required':changed,
                'runtime_changed':False,'station_data_changed':False,
                'resident':self.resident_status(),
                'next_step':('Restart CulsmaOS, reconnect this MCP server, then verify station_status.' if changed else
                    'This connection uses the selected profile. Verify station_status for actual resident readiness.')}

    def resident_status(self):
        if self.observation is None:
            return {'status':'not_observed','driver':None}
        from culsma_os.program_manager.models import ConsoleReadRequest, ConsoleReadError
        try:
            host=self.observation.execute(ConsoleReadRequest('station')).data['host']
            return {'status':host['status'],'driver':host.get('capabilities',{}).get('driver')}
        except ConsoleReadError:
            return {'status':'unavailable','driver':None}


class WorkflowSimulationSettingInteractor:
    def __init__(self, repository):
        self.repository = repository

    def status(self):
        return self.repository.read()

    def update(self, enabled, revision):
        if type(enabled) is not bool or type(revision) is not int or revision < 0:
            raise ValueError("WORKFLOW_SIMULATION_SETTING_INVALID")
        return self.repository.update(enabled, revision)


class ConsoleWorkflowSimulationSettingInteractor(AuthorizedInteractor):
    required_capability = "configuration:activate"

    def __init__(self, tokens, resident):
        super().__init__(tokens)
        self.resident = resident

    def perform(self, request):
        from .models import WorkflowSimulationSettingRequest
        from culsma_os.program_manager.models import ConsoleProgramError
        if (not isinstance(request, WorkflowSimulationSettingRequest) or type(request.enabled) is not bool
                or type(request.revision) is not int or request.revision < 0):
            raise ConsoleProgramError("WORKFLOW_SIMULATION_SETTING_INVALID")
        try:
            return self.resident.execute({"action": "workflow-simulation-setting",
                "workflow_enabled": request.enabled, "workflow_revision": request.revision})
        except OSError as error:
            raise ConsoleProgramError("PROGRAM_HOST_RESPONSE_UNAVAILABLE", "unavailable") from error
        except ValueError as error:
            raise ConsoleProgramError(str(error), "conflict") from error
