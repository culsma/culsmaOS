from dataclasses import replace
from .repository import DeviceRepository, DeviceInspectionRepository


class DeviceInteractor:

    def __init__(self, repository: DeviceRepository, readiness, configured_snapshot=None):
        self.repository = repository
        self.readiness = readiness
        self.configured_snapshot = configured_snapshot
        self.restored_consumption = None
        self.workspace_state = None

    def register(self, snapshot):
        if snapshot.mode not in ("simulation", "physical"):
            raise ValueError("OS_DEVICE_MODE_UNSUPPORTED")
        self.repository.put(snapshot)

    def get(self, device_id):
        """Planning and execution use the loaded device, even before first admission."""
        if self.configured_snapshot is None or self.configured_snapshot.device_id != device_id:
            raise KeyError(device_id)
        return self.configured_snapshot

    def require_session_configuration(self):
        if self.configured_snapshot is not None:
            current = self.repository.get(self.configured_snapshot.device_id)
            if not self.matches_session(current):
                raise ValueError("DEVICE_SESSION_CONFIGURATION_MISMATCH")

    def matches_session(self, current):
        expected = self.configured_snapshot
        if current.instrument_drivers is None:
            # Older records can acquire driver metadata on admission without
            # treating this as a change to the run's device configuration.
            expected = replace(expected, instrument_drivers=None)
        return current == expected

    def admit_session(self, allow_reconfiguration=False):
        if self.configured_snapshot is None:
            return
        try:
            current = self.repository.get(self.configured_snapshot.device_id)
        except KeyError:
            self.register(self.configured_snapshot)
            return
        if not self.matches_session(current) and not allow_reconfiguration:
            raise ValueError("DEVICE_SESSION_CONFIGURATION_MISMATCH")
        self.register(self.configured_snapshot)

    def validate_ready(self, context):
        # A prepared action must still match both the worker and its durable admission.
        configured = self.get(context.device_id)
        registered = self.repository.get(context.device_id)
        expected = (context.mode, context.configuration_revision, context.calibration_revision)
        if any((d.mode, d.configuration_revision, d.calibration_revision) != expected
               for d in (configured, registered)):
            raise ValueError("DEVICE_CONFIGURATION_STALE")
        self.readiness.check_ready()

    def select_simulation_run(self, run_id):
        if getattr(self.readiness, 'simulation_scope', 'station') != 'run':
            return
        if self.configured_snapshot.mode != 'simulation':
            raise ValueError('SIMULATION_SCOPE_REQUIRES_SIMULATION')
        self.readiness.begin_simulation_run(run_id)
        if self.workspace_state is not None:
            self.workspace_state.select_simulation_run(run_id)

    def prepare_simulation_loading(self, run_id, plan):
        """Pass the same planned loading to an optional independent run simulator."""
        configure = getattr(self.readiness, 'configure_simulation_loading', None)
        if (configure is None or getattr(self.readiness, 'simulation_scope', 'station') != 'run'):
            return
        if self.configured_snapshot.mode != 'simulation' or plan['run_id'] != run_id:
            raise ValueError('SIMULATION_LOADING_SCOPE_INVALID')
        from copy import deepcopy
        from .models import SimulationLoadingRequest
        configure(SimulationLoadingRequest(run_id, self.configured_snapshot.configuration_revision,
            plan['fingerprint'], tuple(deepcopy(plan['loadout'])), tuple(deepcopy(plan['supplies']))))

    def restore_workspace_positions(self, device_id):
        stored = self.workspace_state.manual_placement(device_id) if self.workspace_state else None
        if stored is None:
            return
        restore = getattr(self.readiness, 'restore_labware_positions', None)
        if restore is None:
            raise ValueError('WORKSPACE_POSITION_RESTORE_UNSUPPORTED')
        restore(stored[1], stored[2])

    @staticmethod
    def restore_supply_loads(port, loads):
        active, consumption = loads
        if active:
            restore = getattr(port, 'restore_supply_loads', None)
            if restore is None:
                raise ValueError('SUPPLY_RESTORE_UNSUPPORTED')
            restore(active)
        return consumption

    def restore_consumables(self, device_id, evidence):
        self.restore_workspace_positions(device_id)
        consumption = (self.restore_supply_loads(self.readiness, self.workspace_state.current_loads(device_id))
                       if self.workspace_state else evidence.known_consumption(device_id))
        # A new load can have the same count as the previous restoration.
        # Restore the authoritative current-load cursor even when its count is unchanged.
        restore_positions = getattr(self.readiness, 'restore_consumable_positions', None)
        if restore_positions is not None and self.workspace_state is not None:
            restore_positions(consumption, self.workspace_state.position_history(device_id))
        else:
            self.readiness.restore_consumables(consumption)
        self.restored_consumption = dict(consumption)


class DeviceInspectionInteractor:
    """Assemble owner observations; never load a session or advance execution."""
    def __init__(self, repository: DeviceInspectionRepository, state, current_device=None):
        self.repository, self.state = repository, state
        self.current_device = current_device

    def execute(self):
        from datetime import datetime, timezone
        with self.state.session() as resources:
            if self.current_device is None:
                # Offline inspection has only historical OS records.
                devices = self.repository.snapshots()
                registered = bool(devices)
                source = 'last_admission' if devices else 'unavailable'
            else:
                device = self.current_device()
                devices = (device,) if device is not None else ()
                registered = device is not None and self.repository.registered(device.device_id)
                source = 'active' if devices else 'unavailable'
            reports = [self.describe(device, resources) for device in devices]
            return {'source': 'os_records', 'observed_at': datetime.now(timezone.utc).isoformat(),
                    'consistency': 'one_read_snapshot_per_store', 'hardware_observed': False,
                    **self.state.sources(),
                    'registration': 'recorded' if registered else 'not_recorded',
                    'configuration_source': source,
                    'devices': reports,
                    'resources': {key: value for key, value in resources.items() if key not in ('station_usage', 'current_stock')}}

    def preparation_snapshot(self, catalogue, configured=None):
        """Match a preview to the loaded device, or an explicit offline configuration."""
        with self.state.session() as resources:
            device = self.current_device() if self.current_device is not None else configured
            if (device is None or device.device_id != catalogue.get('device_id')
                    or device.configuration_revision != catalogue.get('configuration_revision')):
                raise ValueError('SETUP_DEVICE_SNAPSHOT_UNAVAILABLE: The loading catalogue does not match the active device configuration.')
            device.verify_workspace_capabilities(catalogue)
            observation = self.state.get(device, resources)
            positions = observation['positions']
            if observation['unresolved_operations']:
                raise ValueError('SETUP_DEVICE_EXECUTION_UNRESOLVED: Review the previous unresolved execution before preparing another experiment.')
            if positions['status'] == 'unknown':
                raise ValueError('SETUP_DEVICE_POSITION_UNKNOWN: Review the unresolved workstation movement before preparing another experiment.')
            return device, positions['current'] or {}

    def describe(self, device, resources):
        state = self.state.get(device, resources)
        return {'device_id': device.device_id, 'mode': device.mode,
                'instrument_drivers': device.instrument_drivers,
                'configuration_revision': device.configuration_revision,
                'calibration_revision': device.calibration_revision, 'simulation_scope': device.simulation_scope,
                'positions': state['positions'], 'evidence_accounting': state['evidence_accounting'],
                'unresolved_operations': [self.describe_operation(op) for op in state['unresolved_operations']],
                'consumables': state['consumables']}

    def describe_operation(self, operation):
        attempt, receipt = operation.attempt, operation.evidence
        return {'run_id': attempt.run_id, 'attempt_id': attempt.attempt_id, 'effect_id': attempt.effect_id,
                'step_id': attempt.context.get('step_id'),
                'operation_kind': attempt.context.get('description', {}).get('operation_kind', 'transfer'),
                'status': receipt.outcome if receipt else 'awaiting_evidence'}


class DeviceProfileInteractor:
    def __init__(self, discovery):
        self.discovery = discovery

    def describe(self):
        profiles, unavailable = self.discovery.discover()
        return {'profiles':[{'driver':name,**profile.describe()} for name,profile in profiles.items()],
                'unavailable':list(unavailable)}

    def validate(self, driver, configuration):
        profiles, unavailable = self.discovery.discover()
        if driver not in profiles:
            return {'valid':False,'diagnostics':[{'code':'PROFILE_UNAVAILABLE','path':'/driver',
                'message':'Install a driver with the offline configuration profile capability'}],
                'scope':'No device or program preflight performed'}
        return profiles[driver].validate(configuration)

    def export_layout(self, driver, configuration):
        profiles, _ = self.discovery.discover()
        profile = profiles.get(driver)
        if profile is None or profile.describe().get('layout_export_supported') is not True:
            return None
        artifact = profile.export_layout(configuration)
        self.validate_layout_archive(artifact, configuration)
        return artifact

    def validate_layout_archive(self, artifact, configuration):
        import base64
        import binascii
        import hashlib
        import json
        import re
        from ..driver_framework.models import LayoutExportError
        if (not isinstance(artifact, dict) or artifact.get('encoding') != 'base64'
                or artifact.get('media_type') != 'application/zip'
                or not isinstance(artifact.get('name'), str)
                or re.fullmatch(r'[A-Za-z0-9_-]+\.zip', artifact['name']) is None
                or not isinstance(artifact.get('content'), str) or len(artifact['content']) > 4000000):
            raise LayoutExportError('Invalid native layout archive descriptor')
        try:
            content = base64.b64decode(artifact['content'], validate=True)
        except (ValueError, binascii.Error) as error:
            raise LayoutExportError('Invalid layout archive encoding') from error
        fingerprint = hashlib.sha256(json.dumps(configuration,sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        if (not content.startswith(b'PK\x03\x04')
                or hashlib.sha256(content).hexdigest() != artifact.get('sha256')
                or fingerprint != artifact.get('configuration_sha256')):
            raise LayoutExportError('Layout archive differs from the saved configuration')

    def import_layout(self, driver, source):
        import base64
        import binascii
        import hashlib
        import json
        from ..driver_framework.models import LayoutImportError
        if (not isinstance(source, dict) or set(source) != {'name','encoding','content'}
                or source['encoding'] != 'base64' or not isinstance(source['name'],str)
                or not 1 <= len(source['name']) <= 180 or '/' in source['name'] or '\\' in source['name']
                or not isinstance(source['content'],str) or len(source['content']) > 1400000):
            raise LayoutImportError('Invalid bounded layout source')
        try:
            content = base64.b64decode(source['content'],validate=True)
        except (ValueError,binascii.Error) as error:
            raise LayoutImportError('Invalid layout source encoding') from error
        if not 1 <= len(content) <= 1024*1024:
            raise LayoutImportError('Layout source size is outside the import limit')
        profiles, _ = self.discovery.discover()
        profile = profiles.get(driver)
        if profile is None or profile.describe().get('layout_import_supported') is not True:
            return None
        result = profile.import_layout(content,source['name'])
        self.validate_layout_import(result,source['name'],hashlib.sha256(content).hexdigest())
        if result['complete'] and not profile.validate(result['configuration']).get('valid'):
            raise LayoutImportError('Imported configuration is not valid for its owning profile')
        return json.loads(json.dumps(result,allow_nan=False))

    def validate_layout_import(self, result, name, fingerprint):
        import json
        from ..driver_framework.models import LayoutImportError
        if (not isinstance(result,dict) or result.get('schema') != 'culsma_layout_import_v1'
                or result.get('source') != {'name':name,'sha256':fingerprint}
                or type(result.get('complete')) is not bool or not isinstance(result.get('candidate_configuration'),dict)
                or not isinstance(result.get('objects'),list) or not 1 <= len(result['objects']) <= 4096
                or not isinstance(result.get('diagnostics'),list) or len(result['diagnostics']) > 8192
                or result.get('activation') != 'not_applied' or result.get('physical_observation') is not False):
            raise LayoutImportError('Invalid configuration import report')
        if (result['complete'] and (result.get('configuration') != result['candidate_configuration'] or result['diagnostics'])
                or not result['complete'] and result.get('configuration') is not None):
            raise LayoutImportError('Incomplete conversion cannot supply an accepted configuration')
        try:
            encoded = json.dumps(result,allow_nan=False)
            if len(encoded.encode()) > 2000000:
                raise ValueError()
            from math import isfinite
            for row in result['objects']:
                if (not isinstance(row,dict) or any(not isinstance(row.get(k),str) for k in ('id','model','category','parent','site'))
                        or type(row.get('mapped')) is not bool or not isinstance(row.get('origin_mm'),list)
                        or len(row['origin_mm']) != 3 or any(type(v) not in (int,float) or not isfinite(v) for v in row['origin_mm'])
                        or type(row.get('angle_deg')) not in (int,float) or not isfinite(row['angle_deg'])):
                    raise ValueError()
            names = [row['id'] for row in result['objects']]
            if len(set(names)) != len(names) or any(not isinstance(name,str) or not name for name in names):
                raise ValueError()
            for row in result['diagnostics']:
                if not isinstance(row.get('code'),str) or not isinstance(row.get('message'),str):
                    raise ValueError()
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise LayoutImportError('Malformed configuration import data') from error

    def program_bindings(self, driver, configuration):
        profiles, _ = self.discovery.discover()
        profile = profiles.get(driver)
        project = getattr(profile,'program_bindings',None)
        return project(configuration) if callable(project) else None


from dataclasses import asdict
import json
import re
from .models import DeviceProfileRequest, DeviceProfileQueryPort, DeviceProfileQueryError


class ResidentDeviceProfileInteractor:
    def __init__(self, profiles: DeviceProfileQueryPort):self.profiles=profiles

    def execute(self, value):
        if not isinstance(value,dict) or set(value)-{'action','driver','configuration','layout_source'}:
            raise ValueError('DEVICE_PROFILE_REQUEST_INVALID')
        try:request=DeviceProfileRequest(**value)
        except TypeError as error:raise ValueError('DEVICE_PROFILE_REQUEST_INVALID') from error
        if not isinstance(request.action,str) or request.action not in {'describe','validate','export_layout','import_layout','program_bindings'}:
            raise ValueError('DEVICE_PROFILE_REQUEST_INVALID')
        if request.action=='describe':
            if any(v is not None for v in (request.driver,request.configuration,request.layout_source)):
                raise ValueError('DEVICE_PROFILE_REQUEST_INVALID')
            return self.validate_response('describe',self.profiles.describe())
        if not isinstance(request.driver,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,100}',request.driver) is None:
            raise ValueError('DEVICE_PROFILE_REQUEST_INVALID')
        importing=request.action=='import_layout'
        if (importing and (not isinstance(request.layout_source,dict) or request.configuration is not None)
                or not importing and (not isinstance(request.configuration,dict) or request.layout_source is not None)):
            raise ValueError('DEVICE_PROFILE_REQUEST_INVALID')
        try:
            if len(json.dumps(value,allow_nan=False).encode())>2*1024*1024:raise ValueError('too large')
        except (TypeError,ValueError,RecursionError) as error:raise ValueError('DEVICE_PROFILE_REQUEST_INVALID') from error
        try:
            result = self.profiles.import_layout(request.driver,request.layout_source) if importing else getattr(self.profiles,request.action)(request.driver,request.configuration)
            return self.validate_response(request.action,result)
        except ValueError as error:
            # Known driver diagnostics are codes, not native exception text or paths.
            code=getattr(error,'code','DEVICE_PROFILE_QUERY_REJECTED')
            raise ValueError(code if isinstance(code,str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,99}',code) else 'DEVICE_PROFILE_QUERY_REJECTED') from error


    def validate_response(self,action,result):
        if result is None and action not in {'describe','validate'}:return None
        if not isinstance(result,dict):raise ValueError('DEVICE_PROFILE_RESPONSE_INVALID')
        try:
            if len(json.dumps(result,allow_nan=False).encode())>4*1024*1024-2048:
                raise ValueError('DEVICE_PROFILE_RESPONSE_TOO_LARGE')
        except (TypeError,ValueError,RecursionError) as error:
            raise ValueError('DEVICE_PROFILE_RESPONSE_INVALID') from error
        return result


class RemoteDeviceProfileInteractor:
    def __init__(self,resident):self.resident=resident

    def query(self,request: DeviceProfileRequest):
        try:return self.resident.execute({'action':'configuration-profile','profile_request':asdict(request)})
        except OSError as error:raise DeviceProfileQueryError('CONFIGURATION_PROFILE_HOST_UNAVAILABLE','unavailable') from error
        except ValueError as error:
            code=str(error)
            raise DeviceProfileQueryError(code if re.fullmatch(r'[A-Z][A-Z0-9_]{0,99}',code) else 'CONFIGURATION_PROFILE_QUERY_REJECTED','conflict') from error

    def describe(self):return self.query(DeviceProfileRequest('describe'))
    def validate(self,driver,configuration):return self.query(DeviceProfileRequest('validate',driver,configuration))
    def export_layout(self,driver,configuration):return self.query(DeviceProfileRequest('export_layout',driver,configuration))
    def import_layout(self,driver,source):return self.query(DeviceProfileRequest('import_layout',driver,layout_source=source))
    def program_bindings(self,driver,configuration):return self.query(DeviceProfileRequest('program_bindings',driver,configuration))


class StationCapabilitiesInteractor:
    """Configured driver ports, never permissions or physical device discovery."""
    def __init__(self, driver, *, layout=False, loading_plan=False, labware_editor=False,
                 simulated_tip_replacement=False, fault_test=False):
        self.driver = driver
        self.support = dict(layout=layout, loading_plan=loading_plan, labware_editor=labware_editor,
                            simulated_tip_replacement=simulated_tip_replacement, fault_test=fault_test)

    def describe(self):
        reasons = {
            'layout': 'The selected driver has no layout reader.',
            'loading_plan': 'This driver uses preconfigured program bindings rather than a separate loading plan.',
            'labware_editor': 'The selected driver has no quick labware editor. Saved configuration editing is separate.',
            'simulated_tip_replacement': 'This session has no stock-replacement port. Normal simulation does not require manual replenishment.',
            'fault_test': 'The selected driver has no detached diagnostic-test port.'}
        return {'schema':'culsma_station_capabilities_v1','driver':self.driver,
                'source':'configured_driver_ports','physical_observation':False,
                'features':{key:{'supported':bool(value),'reason':None if value else reasons[key]}
                            for key,value in self.support.items()}}
