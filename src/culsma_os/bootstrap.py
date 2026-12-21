"""Composition only: select factories and inject all concrete implementations."""

from contextlib import closing, contextmanager
from importlib.metadata import entry_points
import os
from .lifecycle_manager.run.language import LanguageExecution
from .lifecycle_manager.run.checkpoint import RunCheckpoint
from .driver_framework.models import DriverLoadError
from .storage import DatabaseConnection
from .api import CulsmaOSClient, OSApplication
from .system import System
from .lifecycle_manager.run.repository import SqliteTaskRepository
from .lifecycle_manager.run.submission import InitialCheckpoint
from .program_manager.interactors.projection import GroupProjectionInteractor
from .lifecycle_manager.run.submission import RunSubmission
from .lifecycle_manager.run.host import RunHost
from .lifecycle_manager.run.status import RunTransitions
from .program_manager.interactors.host import OSRunHostInteractor
from .program_manager.interactors.report import RunReportBuilder
from .device_manager.repository import SqliteDeviceRepository
from .device_manager.interactors import DeviceInteractor
from culsma_os.program_manager.repositories.address_bindings import SqliteSpaceRepository
from culsma_os.program_manager.placement.address_bindings import WorkspaceAddressBindings
from .system.state.manager import SystemStateManager
from .driver_framework.interactors import (
    DriverGatewayInteractor,
    NormalizedReceiptInteractor,
    DriverLoaderInteractor,
)
from .program_manager.interactors.transfer_preparation import TransferPreparationInteractor
from .program_manager.interactors.transfer_intents import MagneticTransferInteractor, CentrifugeTransferInteractor
from .device_manager.instruments.pipetting.interactors import PipettingExecutionPreparationInteractor
from .program_manager.interactors.processing_preparation import ProcessingPreparationInteractor
from .device_manager.instruments.plate_transport.interactors import PlateTransportExecutionPreparationInteractor
from .device_manager.instruments.providers import InstrumentPreparationFactory
from culsma_os.scheduler.access.storage.occupancy import SqliteOccupancyRepository
from culsma_os.scheduler.access.storage.reservations import SqliteRunReservationRepository
from culsma_os.scheduler.access.occupancy import ResourceOccupancy
from culsma_os.scheduler.access.reservations import RunReservations
from culsma_os.system.state.consumables import LoadedConsumables, ConsumableLedger, SupplyLoadState
from .resource_manager.interactors import InventoryUsageInteractor
from .program_manager.interactors.safety import RunSafetyInteractor
from .event_journal.repositories.evidence import SqliteEvidenceRepository
from .event_journal.repositories.events import SqliteRunEventRepository
from .event_journal.interactors.evidence import EvidenceInteractor
from .material_system.repositories.local import LocalMaterialRepository
from .material_system.interactors import MaterialInteractor
from .scheduler.repository import SqliteOperationRepository
from .scheduler.interactors import RunSchedulerInteractor, OperationSchedulerInteractor, GroupOperationInteractor, RunExecution
from .lifecycle_manager.run.lifecycle import RunLifecycle
from .lifecycle_manager.host_lease import HostOwnership
from .lifecycle_manager.run.cancellation import RunCancellation
from .lifecycle_manager.run.finalization import RunFinalization
from .lifecycle_manager.run.recovery import RunRecovery




class OSApplicationFactory:

    def __init__(self, session_factories=None, run_execution_factory=RunExecution):
        self.run_execution_factory = run_execution_factory
        self.session_factories = {} if session_factories is None else session_factories

    def execution_factory(self, driver_name):
        from types import SimpleNamespace
        return self.device_factory(SimpleNamespace(driver_name=driver_name))

    def device_factory(self, context):
        factory = self.session_factories.get(context.driver_name)
        if factory is None:
            matches = list(
                entry_points(group="culsma.os_devices", name=context.driver_name)
            )
            if len(matches) != 1:
                raise DriverLoadError(f"OS_DEVICE_NOT_SUPPORTED: {context.driver_name}")
            factory = matches[0].load()()
        return factory

    def build(self, context, *, external_simulation=False):
        from .system.state.storage import SystemStateStore
        factory = self.device_factory(context)
        from .system.state.storage import StationPathInteractor
        context = self.execution_context(context, factory)
        station_id = context.station_id
        from .driver_framework.execution_mode import ExecutionSelectionInteractor
        if callable(getattr(factory, 'execution_implementations', None)):
            execution_selection = ExecutionSelectionInteractor()
            port, snapshot, positions, capacities, receipt_mapper = execution_selection.build(factory, context)
        else:
            if (context.execution_selection is not None
                    or ExecutionSelectionInteractor().configuration(context).get('execution_selection') is not None):
                raise DriverLoadError('EXECUTION_SELECTION_PROVIDER_UNSUPPORTED')
            port, snapshot, positions, capacities, receipt_mapper = factory.build(context)
        if external_simulation and snapshot.mode != "simulation":
            port.close()
            raise ValueError("EXTERNAL_SIMULATION_REQUIRED")
        try:
            from .system.layout.catalogue import SystemLayout
            catalogue = port.describe_workspace() if snapshot.setup_required else None
            layout = SystemLayout.from_driver(port, catalogue, capacities, snapshot.labware_geometries)
            context = StationPathInteractor().activate(context)
            store = SystemStateStore.for_context(context)
        except BaseException:
            port.close()
            raise
        connections = [store.open() for _ in range(8)]
        codec = RunCheckpoint()
        task_repository = SqliteTaskRepository(connections[0])
        environment = connections[4]
        device = DeviceInteractor(SqliteDeviceRepository(environment), port, snapshot)
        from .program_manager.interactors.workspace import RunWorkspaceInteractor, WorkspaceCheckpointInteractor
        space = WorkspaceAddressBindings(
            SqliteSpaceRepository(connections[2]), positions, layout, snapshot.labware_geometries,
            RunWorkspaceInteractor(task_repository, codec, strict=context.workspace_config_path is not None),
        )
        gateway = DriverGatewayInteractor(port, device, receipt_mapper)
        from .run_progress.execution import RunProgressExecution
        from .run_progress.repository import RunProgressRepository
        gateway.progress = RunProgressExecution(RunProgressRepository(connections[1]))
        transfer = TransferPreparationInteractor(space, device, gateway, snapshot.device_id, (CentrifugeTransferInteractor(), MagneticTransferInteractor()),
            preparation=PipettingExecutionPreparationInteractor(gateway),
            transfer_assessor=getattr(port, 'transfer_assessor', None))
        from culsma_os.system.state.storage.positions import SqliteLabwarePositionRepository
        from culsma_os.system.state.labware_positions import LabwarePositions
        from culsma_os.program_manager.placement.movement_planning import MovementPlanner
        from .device_manager.instruments.receipts import InstrumentReceipts
        from .device_manager.instruments.plate_transport.receipts import MovementReceipt
        receipts = InstrumentReceipts()
        station_repository = SqliteRunReservationRepository(
            store.open(), store.dispatch_lock_path, scope=store.scope)
        owns = store.scope.selector(snapshot, station_repository)
        placement = LabwarePositions(SqliteLabwarePositionRepository(environment), snapshot, str(context.database_path.resolve()), movement=MovementReceipt, include=owns)
        motion = MovementPlanner(space, snapshot, positions=placement.positions, require_known=placement.require_known)
        device_processing = InstrumentPreparationFactory.build_processing(gateway, motion.placement)
        processing = ProcessingPreparationInteractor(space, device, gateway, snapshot.device_id,
            devices=device_processing)
        from .program_manager.interactors.preflight import ProgramPreflightInteractor
        from .scheduler.conditions import ProcessingConditionProjectionInteractor
        condition_projection = ProcessingConditionProjectionInteractor(processing, space, snapshot, motion.placement)
        from .resource_manager.repository import SqliteInventoryUsageRepository
        inventory = SqliteInventoryUsageRepository(environment)
        resources = InventoryUsageInteractor(inventory)
        from functools import partial
        self.migrate_state(store, environment)
        usage = ConsumableLedger(resources, station_repository, source=snapshot.mode + ':local-journal-v1',
                                transaction=partial(DatabaseConnection.transaction, environment))
        evidence = EvidenceInteractor(
            SqliteEvidenceRepository(environment, requires_posting=receipts.requires_posting),
            SqliteRunEventRepository(connections[7]),
            usage if store.scope.station_stock(snapshot) else None, batch_fields=receipts.batch_fields, include=owns,
        )
        processing.evidence = evidence
        from .resource_manager.repository import SqliteSupplyLoadRepository
        consumables = LoadedConsumables(device.get, evidence, SqliteSupplyLoadRepository(environment),
                                                  stock=inventory.stock)
        system_state = self.build_system_state(store, consumables=consumables, positions=placement,
                                               evidence=evidence, usage=usage, device=snapshot)
        device.system_state = system_state
        preflight = ProgramPreflightInteractor(space, snapshot,
            {"Mutation": transfer, "env_hold": processing, "agit": processing, "sep": processing, "frac": processing},
            motion=motion, conditions=condition_projection, read_state=system_state.projection_snapshot)
        host = LanguageExecution(processing_capabilities=snapshot.processing_capabilities, preflight=preflight, execution_mode=snapshot.mode)
        preparation = InitialCheckpoint(host, self.build_workspace_catalog(context), WorkspaceCheckpointInteractor(codec))
        resource = ResourceOccupancy(SqliteOccupancyRepository(connections[3]), system_state)
        state = RunTransitions(task_repository, host, evidence)
        tasks = RunSubmission(task_repository, preparation, state)
        from .device_manager.instruments.sqlite_repository import LegacyRunMethodCheck
        gateway.legacy_method_selections = LegacyRunMethodCheck(context.database_path)
        material = MaterialInteractor(LocalMaterialRepository(connections[5]), codec)
        execution = RunHost(tasks, host, state, material=material)
        operation_repository = SqliteOperationRepository(connections[6])
        from .scheduler.conditions import ProcessingConditionInteractor
        from .scheduler.interactors import MotionSchedulerInteractor
        motions = MotionSchedulerInteractor(motion, execution, gateway, resource, evidence, device, state,
            space=space, device_id=snapshot.device_id, preparation=PlateTransportExecutionPreparationInteractor(gateway))
        conditions = ProcessingConditionInteractor(evidence, gateway, resource, motions,
            preparation=device_processing.preparers["magnetic_separation"])
        safety = RunSafetyInteractor(tasks, execution, evidence, material, conditions, motions)
        reservations = RunReservations(station_repository, safety, station_id,
            str(context.database_path.resolve()), snapshot)
        resource.reservations = reservations
        gateway.reservations = reservations
        projection = GroupProjectionInteractor(codec)
        from .scheduler.interactors import LogicalEffectInteractor
        logical = LogicalEffectInteractor(transfer, evidence, material, codec)
        groups = GroupOperationInteractor(operation_repository, execution, transfer, resource, device, space, gateway, evidence, material, state, projection, logical)
        operations = OperationSchedulerInteractor(
            operation_repository,
            execution,
            transfer,
            resource,
            device,
            space,
            gateway,
            evidence,
            material,
            state,
            groups,
            logical,
            planners={"Mutation": transfer, "env_hold": processing, "agit": processing, "sep": processing, "frac": processing},
            motions=motions,
            conditions=conditions,
        )
        from .program_manager.repositories.setup import SqliteRunSetupRepository
        from .lifecycle_manager.run.setup import RunSetup
        from .program_manager.interactors.setup_requirements import SetupRequirementsInteractor
        from .program_manager.placement.loading_plan import WorkspacePlanningInteractor
        space.setup_addresses = ({(p.address.labware, p.address.well) for p in layout.describe()}
                                 if catalogue is not None else {(a.labware, a.well) for a in positions.values()})
        runs = RunSchedulerInteractor(tasks, execution, reservations, device, evidence)
        run_execution = self.run_execution_factory(tasks, runs, operations)
        setup = RunSetup(SqliteRunSetupRepository(connections[0]), tasks, state, host, codec,
            SetupRequirementsInteractor(codec, device_processing), WorkspacePlanningInteractor(layout), catalogue, snapshot,
            reservations, evidence, space.workspaces, device,
            resolve_prefix=run_execution.interrupted.resolve_confirmed_prefix)
        tasks.setup = setup
        gateway.setup = setup
        finalization = RunFinalization(tasks, state, safety, reservations, conditions, resource, evidence)
        finalization.cancellation = RunCancellation(evidence, gateway, system_state)
        recovery = RunRecovery(
            tasks, execution, evidence, material, state, resource, projection, logical, finalization, motions, run_execution
        )
        lifecycle = RunLifecycle(
            tasks,
            runs,
            operations,
            recovery,
            state,
            device,
            evidence,
            snapshot.device_id,
            conditions,
            finalization,
            run_execution=run_execution, external_simulation=external_simulation,
        )
        report = RunReportBuilder(host, material, setup, evidence=evidence)
        handoff = None
        if external_simulation:
            from .program_manager.interactors.external_simulation import ExternalSimulationHandoffInteractor
            from .program_manager.repositories.external_simulation import SqliteExternalSimulationRepository
            handoff = ExternalSimulationHandoffInteractor(
                SqliteExternalSimulationRepository(connections[0]), tasks, material, host, snapshot, station_id, space)
        system = System(
            station_id=station_id, layout=layout, state=system_state, devices=device, programs=tasks,
            materials=material, resources=resources, scheduler=runs, journal=evidence,
            lifecycle=lifecycle, execution=execution, report=report,
            external_simulation=handoff,
        )
        run_host = OSRunHostInteractor(
            system.programs, system.lifecycle, system.execution, system.materials,
            connections, gateway, system.report,
        )
        return OSApplication(run_host, CulsmaOSClient(system))

    def build_resident_host(self, settings):
        from .lifecycle_manager.resident.host import ResidentHost
        from .lifecycle_manager.resident.status import ResidentStatus
        from .lifecycle_manager.resident.configuration import ResidentConfiguration
        from .lifecycle_manager.repository import SqliteResidentConfigurationRepository
        from .program_manager.repositories.queue import SqliteRunQueueRepository
        from .program_manager.interactors.compilation import CompilationInteractor
        from .program_manager.interactors.resident import ResidentCommandInteractor
        from .program_manager.adapters.resident import ResidentSocketAdapter
        from dataclasses import replace
        from .system.state.storage import StationPathInteractor
        settings = replace(settings, context=StationPathInteractor().activate(settings.context))
        connection = DatabaseConnection(settings.context.database_path).open()
        configuration = ResidentConfiguration(SqliteResidentConfigurationRepository(connection),connection)
        settings = replace(settings,context=configuration.restore(settings.context))
        status = ResidentStatus(settings.poll_interval)
        command_factory = ResidentCommandFactory(self)
        commands = command_factory.build(settings.context,status,configuration)
        return ResidentHost(settings,status,HostLeaseFactory().build(settings.context,settings.socket_path),
            commands,ResidentSocketAdapter(settings.socket_path,commands),ResidentWorkerFactory(self),configuration,command_factory)


    @staticmethod
    def migrate_state(store, connection):
        from .system.state.storage.migration import SystemDatabaseMigration
        from .system.state.storage.positions import SqliteLabwarePositionRepository
        from .device_manager.repository import SqliteDeviceRepository
        SqliteDeviceRepository(connection)
        SqliteLabwarePositionRepository(connection)
        from .system.layout.repository import SqliteStationFloorPlanRepository
        from .lifecycle_manager.repository import SqliteWorkflowSimulationSettingRepository
        from .lifecycle_manager.station_service import StationServiceRepository
        SqliteStationFloorPlanRepository(connection)
        StationServiceRepository(connection)
        SqliteWorkflowSimulationSettingRepository.initialize_schema(connection)
        SystemDatabaseMigration(store).apply(connection)

    def execution_context(self, context, factory=None):
        """Bind worker, resident services and inspectors to the same selection."""
        from dataclasses import replace
        from .driver_framework.execution_mode import ExecutionSelectionInteractor
        from .system.state.storage import StationPathInteractor
        if context.execution_selection is None:
            if factory is None and context.config_path is not None:
                factory = self.device_factory(context)
            if callable(getattr(factory, 'execution_implementations', None)):
                context = replace(context, execution_selection=ExecutionSelectionInteractor().selection(factory, context))
        return StationPathInteractor().bind(context)

    def inspection_store(self, context, factory=None):
        from .system.state.storage import SystemStateStore
        return SystemStateStore.for_context(self.execution_context(context, factory))

    def configuration_state(self, context, factory, path):
        """Resolve the candidate like a new worker, without starting a driver or writing state."""
        from dataclasses import replace
        target = replace(context, config_path=path, execution_selection=None)
        return self.build_system_state(self.inspection_store(target, factory))

    def build_device_inspector(self, context, current_device=None):
        return self.inspector_from_store(self.inspection_store(context), current_device)

    def inspector_from_store(self, store, current_device):
        from .device_manager.repository import SqliteDeviceInspectionRepository
        from .device_manager.interactors import DeviceInspectionInteractor
        state = self.build_system_state(store)
        repository = SqliteDeviceInspectionRepository(store.local)
        return DeviceInspectionInteractor(repository, state, current_device)

    def build_system_state(self, store, *, device=None, consumables=None, positions=None, evidence=None, usage=None):
        from culsma_os.system.state.storage.positions import SqliteWorkspaceInspectionRepository
        from culsma_os.system.state.labware_positions import LabwarePositionView
        from culsma_os.system.state.storage.current_state import SqliteStateInspectionRepository
        from culsma_os.system.state.current import CurrentSystemState
        from .event_journal.repositories.inspection import SqliteEvidenceInspectionRepository
        from .event_journal.interactors.inspection import EvidenceInspectionInteractor
        state = CurrentSystemState(SqliteStateInspectionRepository(store.local, scope=store.scope), store,
            LabwarePositionView(SqliteWorkspaceInspectionRepository(store.local)),
            EvidenceInspectionInteractor(SqliteEvidenceInspectionRepository(store.local)))
        return SystemStateManager(state, device=device, consumables=consumables, positions=positions, evidence=evidence, usage=usage)

    @staticmethod
    def saved_run_context(context):
        from .system.state.storage import StationPathInteractor
        bound = StationPathInteractor().bind(context)
        if not bound.database_path.is_file():
            raise ValueError("RUN_DATABASE_NOT_FOUND")
        return bound

    @contextmanager
    def open_run_transitions(self, context):
        with closing(DatabaseConnection(context.database_path).open()) as connection:
            yield RunTransitions(SqliteTaskRepository(connection), LanguageExecution(), None)

    def build_run_inspector(self, context):
        from .program_manager.interactors.inspection import RunInspector
        from .system.state.storage import StationPathInteractor
        context = StationPathInteractor().bind(context)
        connections = [DatabaseConnection(context.database_path).open() for _ in range(2)]
        host = LanguageExecution()
        repository = SqliteTaskRepository(connections[0])
        tasks = RunTransitions(repository, host, None)
        material = MaterialInteractor(LocalMaterialRepository(connections[1]), RunCheckpoint())
        from .program_manager.repositories.setup import SqliteRunSetupRepository
        from .lifecycle_manager.run.setup import RunSetupInspectionInteractor
        setup = RunSetupInspectionInteractor(SqliteRunSetupRepository(connections[0]))
        from .storage import ReadOnlyDatabaseSnapshot
        from .program_manager.interactors.run_evidence import RunEvidenceInteractor
        from .event_journal.interactors.inspection import EvidenceInspectionInteractor
        from .event_journal.repositories.inspection import SqliteEvidenceInspectionRepository
        from .material_system.interactors import MaterialInspectionInteractor
        from .material_system.repositories.inspection import SqliteMaterialInspectionRepository
        snapshot = ReadOnlyDatabaseSnapshot(context.database_path)
        evidence = RunEvidenceInteractor(snapshot,
            EvidenceInspectionInteractor(SqliteEvidenceInspectionRepository(snapshot)),
            MaterialInspectionInteractor(SqliteMaterialInspectionRepository(snapshot)))
        report = RunReportBuilder(host, material, setup, fault_reader=evidence.receipt_faults)
        return RunInspector(tasks, report, connections, host, evidence)

    def build_workspace_catalog(self, context):
        if context.workspace_config_path is None:
            return None
        from .program_manager.interactors.workspace import ProgramWorkspaceCatalogInteractor
        from .program_manager.repositories.workspace import FileWorkspaceCatalogRepository
        from .program_manager.interactors.compilation import CompilationInteractor
        from .program_manager.placement.program_profile import WorkspaceProfileInteractor
        return ProgramWorkspaceCatalogInteractor(FileWorkspaceCatalogRepository(context.workspace_config_path),
            CompilationInteractor(), WorkspaceProfileInteractor(), RunCheckpoint())

    def build_run_controller(self):
        from .lifecycle_manager.run.control import RunController
        return RunController(self, HostOwnership(HostLeaseFactory()))

    def build_setup_commands(self):
        from .program_manager.interactors.setup_command import RunSetupCommandInteractor
        return RunSetupCommandInteractor(self, HostOwnership(HostLeaseFactory()))

    def build_program_runner(self):
        from .program_manager.interactors.command import ProgramRunInteractor

        from .program_manager.interactors.compilation import CompilationInteractor
        return ProgramRunInteractor(self, DriverLoaderInteractor(), CompilationInteractor(), HostOwnership(HostLeaseFactory()))


class LanguageProgramExecutorFactory:
    def build(self):
        from .program_manager.interactors.language_entry import (
            LanguageProgramInteractor,
        )

        return LanguageProgramInteractor(OSApplicationFactory().build_program_runner())




class HostLeaseFactory:
    def build(self, context, socket_path=None):
        from .lifecycle_manager.repository import LocalHostLeaseRepository
        from .lifecycle_manager.host_lease import HostLeasePaths
        return LocalHostLeaseRepository(HostLeasePaths().resolve(context, socket_path))



class ResidentWorkerFactory:
    def __init__(self, applications):
        self.applications = applications

    def build(self, context, status):
        from .program_manager.repositories.queue import SqliteRunQueueRepository
        from .program_manager.interactors.resident import ResidentWorkerInteractor
        application = self.applications.build(context)
        connection = DatabaseConnection(context.database_path).open()
        return ResidentWorkerInteractor(application, SqliteRunQueueRepository(connection), connection, status)


class ResidentCommandFactory:
    def __init__(self, applications):
        self.applications = applications

    def build(self, context, status, configuration):
        from .program_manager.repositories.queue import SqliteRunQueueRepository
        from .program_manager.interactors.compilation import CompilationInteractor
        from .program_manager.interactors.resident import ResidentCommandInteractor
        from .program_manager.interactors.workspace import WorkspaceCheckpointInteractor
        inspector = self.applications.build_run_inspector(context)
        runs = inspector.tasks
        catalog = self.applications.build_workspace_catalog(context)
        language, codec = LanguageExecution(), RunCheckpoint()
        preparation = InitialCheckpoint(language, catalog, WorkspaceCheckpointInteractor(codec))
        tasks = RunSubmission(runs.repository, preparation, runs)
        queue = SqliteRunQueueRepository(runs.repository.connection)
        from .program_manager.repositories.setup import SqliteRunSetupRepository
        from .lifecycle_manager.run.setup import RunSetupRequestInteractor
        setup_requests = RunSetupRequestInteractor(SqliteRunSetupRepository(runs.repository.connection), tasks)
        from .system.layout.configured_layout import ConfiguredLayoutInteractor
        factory = self.applications.device_factory(context)
        driver_context = self.applications.execution_context(context, factory)
        layout_reader = getattr(factory, 'build_layout_reader', lambda: None)()
        layout = ConfiguredLayoutInteractor(layout_reader, configuration, context)
        from .system.layout.labware_editor import ResidentLabwareInteractor
        labware_editor = getattr(factory, 'build_labware_editor', lambda: None)()
        labware = ResidentLabwareInteractor(labware_editor, configuration, context) if labware_editor else None
        from .lifecycle_manager.run.setup import RunSetupPreviewInteractor
        from .program_manager.interactors.setup_requirements import SetupRequirementsInteractor
        from .program_manager.placement.loading_plan import WorkspacePlanningInteractor
        workspace_reader = getattr(factory, 'build_workspace_reader', lambda: None)()
        setup_requests.setup_supported = workspace_reader is not None
        from .program_manager.interactors.setup_preflight import SetupProgramPreflightInteractor
        from .program_manager.providers import ProgramPreviewScopeFactory
        store = self.applications.inspection_store(driver_context, factory)
        devices = self.applications.inspector_from_store(store, status.current_device)
        snapshot_reader = getattr(factory, 'build_configuration_snapshot_reader', lambda: None)()
        program_check = SetupProgramPreflightInteractor(devices, ProgramPreviewScopeFactory(), snapshot_reader, context.config_path)
        preview = RunSetupPreviewInteractor(workspace_reader,
            configuration, context, SetupRequirementsInteractor(RunCheckpoint(), InstrumentPreparationFactory.build_processing()),
            WorkspacePlanningInteractor(), LanguageExecution(), program_check,
            program_catalog=catalog)
        from culsma_os.system.supply_replacement import SupplyReplacement
        from .resource_manager.repository import SqliteSupplyLoadRepository
        supply_connection = store.open()
        from .resource_manager.repository import SqliteInventoryUsageRepository
        SqliteInventoryUsageRepository(supply_connection)
        supply_guard=SqliteRunReservationRepository(
            store.open(), store.dispatch_lock_path, scope=store.scope)
        self.applications.migrate_state(store, supply_connection)
        replacement_port=getattr(factory,'build_consumable_replacement',lambda context:None)(driver_context)
        supplies = SupplyReplacement(SupplyLoadState(SqliteSupplyLoadRepository(supply_connection)),
                                     supply_guard, replacement_port, devices.state, status.current_device)
        from .developer_tools.interactors import FaultTestInteractor
        test_port=getattr(factory,'build_fault_tests',lambda context:None)(driver_context)
        fault_tests=FaultTestInteractor(test_port, NormalizedReceiptInteractor(getattr(test_port,'fault_mapper',None), fault_schema=2))
        from .device_manager.interactors import ResidentDeviceProfileInteractor
        from .device_manager.interactors import DeviceProfileInteractor
        from .driver_framework.interactors import DriverProfileInteractor
        profile_queries = ResidentDeviceProfileInteractor(DeviceProfileInteractor(DriverProfileInteractor()))
        from .lifecycle_manager.repository import SqliteWorkflowSimulationSettingRepository
        from .lifecycle_manager.settings.workflow_simulation import WorkflowSimulationSetting
        from .developer_tools.adapters.workflow_readout import WorkflowReadoutSimulator
        from .program_manager.interactors.workflow_simulation import WorkflowSimulationInteractor
        workflow_planner = WorkflowSimulationInteractor(WorkflowReadoutSimulator())
        # A physical worker has no synthetic readout provider. Legacy simulation
        # drivers may not yet publish an explicit execution selection.
        workflow = None
        if driver_context.execution_selection is None or driver_context.execution_selection.simulator is not None:
            workflow = WorkflowSimulationSetting(SqliteWorkflowSimulationSettingRepository(
                supply_connection, context.driver_name))
        from .system.layout.floor_plan import StationFloorPlanInteractor
        from .system.layout.repository import SqliteStationFloorPlanRepository
        from .device_manager.instruments.station_settings import ResidentInstrumentSettings
        instrument_editor = getattr(factory, 'build_instrument_settings', lambda: None)()
        instrument_settings = ResidentInstrumentSettings(instrument_editor, configuration, context)
        floor_plan = StationFloorPlanInteractor(SqliteStationFloorPlanRepository(supply_connection),
            configuration, context, snapshot_reader, instrument_settings)
        from .device_manager.interactors import StationCapabilitiesInteractor
        capabilities = StationCapabilitiesInteractor(context.driver_name, layout=layout_reader is not None,
            loading_plan=workspace_reader is not None, labware_editor=labware_editor is not None,
            simulated_tip_replacement=replacement_port is not None, fault_test=test_port is not None)
        from .lifecycle_manager.station_service import StationServiceRepository, StationService
        service_port = getattr(factory,'build_station_service',lambda context:None)(driver_context)
        permission_port = getattr(factory, 'build_physical_permission', lambda context: None)(driver_context)
        station_service = StationService(StationServiceRepository(supply_connection), service_port,
                                                   configuration, permission_port, run_evidence=inspector.evidence.execute,
                                                   native_debug_enabled=os.getenv("CULSMA_OS_NATIVE_DEBUG") == "1")
        from .lifecycle_manager.resident.configuration import ConfigurationStockCheck
        from functools import partial
        state_for_configuration = partial(self.applications.configuration_state, driver_context, factory)
        from .system.operator_requests import ResidentWorkspaceStateInteractor
        return ResidentCommandInteractor(CompilationInteractor(),tasks,queue,inspector,
            language,codec,status,context,
            devices,configuration,setup_requests,layout,labware,preview,supplies,fault_tests,profile_queries,capabilities,workflow,workflow_planner,
            floor_plan=floor_plan, instrument_settings=instrument_settings, station_service=station_service,
            configuration_preparation=ConfigurationStockCheck(snapshot_reader, state_for_configuration),
            workspace_state=ResidentWorkspaceStateInteractor(status.current_device, devices.state, supply_guard))
