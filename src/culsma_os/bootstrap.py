"""Composition only: select factories and inject all concrete implementations."""

from importlib.metadata import entry_points
import os
from .program_manager.interactors.semantics import HostedRuntimeInteractor
from .program_manager.interactors.codec import RuntimeCheckpointCodecInteractor
from .driver_framework.models import DriverLoadError
from .storage import DatabaseConnection
from .api import CulsmaOSClient, OSApplication
from .program_manager.repositories.runs import SqliteTaskRepository
from .program_manager.interactors.preparation import PreparationInteractor
from .program_manager.interactors.projection import GroupProjectionInteractor
from .program_manager.interactors.runs import TaskInteractor
from .program_manager.interactors.execution import ExecutionHostInteractor
from .program_manager.interactors.run_state import RunStateInteractor
from .program_manager.interactors.host import OSRunHostInteractor, RunReportInteractor
from .device_manager.repository import SqliteDeviceRepository
from .device_manager.interactors import DeviceInteractor
from .device_manager.models import DeviceConfigurationSnapshot, ExecutionFeedbackCapabilities
from .workspace_manager.repository import SqliteSpaceRepository
from .workspace_manager.interactors import SpaceInteractor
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
from .resource_manager.repository import SqliteResourceRepository, SqliteRunReservationRepository
from .resource_manager.interactors import ResourceInteractor, ConsumableInteractor, RunReservationInteractor, StationUsageInteractor
from .program_manager.interactors.safety import RunSafetyInteractor
from .event_journal.repositories.evidence import SqliteEvidenceRepository
from .event_journal.repositories.events import SqliteRunEventRepository
from .event_journal.interactors.evidence import EvidenceInteractor
from .material_system.repositories.local import LocalMaterialRepository
from .material_system.interactors import MaterialInteractor
from .scheduler.repository import SqliteOperationRepository
from .scheduler.interactors import RunSchedulerInteractor, OperationSchedulerInteractor, GroupOperationInteractor, ExecutionStrategyInteractor
from .recovery_manager.interactors import RecoveryInteractor
from .lifecycle_manager.interactors import LifecycleInteractor, RunFinalizationInteractor, HostOwnershipInteractor


class OpentronsSessionFactory:
    """Compose OS DTOs from the plugin's public session description."""

    def build_layout_reader(self):
        try:
            from culsma_opentrons.layout.interactors import ConfiguredLayoutInteractor
            from culsma_opentrons.layout.repository import FileLayoutConfigurationRepository
        except ImportError:
            return None  # Older execution plugins remain usable without this optional reader.
        return ConfiguredLayoutInteractor(FileLayoutConfigurationRepository())

    def execution_implementations(self):
        from .driver_framework.execution_mode import SimulationExecutionImplementation
        from culsma_opentrons.plugin import SimulatorSessionFactory
        options = getattr(SimulatorSessionFactory, 'execution_options', None)
        if options is None:
            return (SimulationExecutionImplementation('opentrons', 'Opentrons official simulator', self.build_selected),)
        return tuple(SimulationExecutionImplementation(v['simulator'], v['label'], self.build_selected)
                     for v in options())

    def legacy_execution_selection(self, configuration):
        return {'mode': configuration.get('mode', 'simulation'), 'simulator': 'opentrons'}

    def configuration_for_execution(self, configuration, selection):
        from copy import deepcopy
        value = deepcopy(configuration)
        value.pop('execution_selection', None)
        if 'mode' in value:
            value['mode'] = selection.mode.value
        return value

    def build(self, context):
        from .driver_framework.execution_mode import ExecutionSelectionInteractor
        return ExecutionSelectionInteractor().build(self, context)

    def build_selected(self, context, selection):
        from .driver_framework.adapters.opentrons import OpentronsExecutionAdapter, OpentronsSessionAdapter

        import json
        configuration = self.configuration_for_execution(json.loads(context.config_path.read_text()), selection)
        session = OpentronsSessionAdapter().create(
            configuration, context.artifacts_dir,
            state_dir=getattr(context, "device_state_dir", None))
        try:
            description = session.describe_session()
            snapshot = DeviceConfigurationSnapshot(
                description.device_id,
                description.mode,
                description.configuration_revision,
                description.shared_resources,
                supports_transfer=True,
                transfer_requirements=getattr(description, "transfer_requirements", ()),
                transfer_selection_capabilities=getattr(session, "transfer_selection_capabilities", lambda: ())(),
                motion_capabilities=getattr(description, "motion_capabilities", {}),
                consumable_capacities=description.consumable_capacities,
                labware_geometries=description.labware_geometries,
                transfer_channels=description.transfer_channels,
                processing_capabilities=description.processing_capabilities,
                instrument_drivers=getattr(session, "instrument_drivers", lambda: None)(),
                feedback_capabilities=(ExecutionFeedbackCapabilities(description.feedback_completion_units)
                    if getattr(description, "feedback_completion_units", None) is not None else None),
            )
            return (
                OpentronsExecutionAdapter(session),
                snapshot,
                description.positions,
                description.capacities,
                NormalizedReceiptInteractor(getattr(session, "fault_mapper", None), fault_schema=2),
            )
        except BaseException:
            session.close()
            raise


class OSApplicationFactory:

    def __init__(self, session_factories=None, execution_strategy_factory=None):
        self.execution_strategy_factory = (ExecutionStrategyInteractor.configured if execution_strategy_factory is None
                                           else execution_strategy_factory)
        self.session_factories = (
            {"opentrons-simulator": OpentronsSessionFactory()}
            if session_factories is None
            else session_factories
        )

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
        from dataclasses import replace
        from .resource_manager.interactors import StationPathInteractor
        station_path = StationPathInteractor().database_path(context)
        context = replace(context, device_state_dir=StationPathInteractor().device_state_directory(context))
        factory = self.device_factory(context)
        from .driver_framework.execution_mode import ExecutionSelectionInteractor
        if callable(getattr(factory, 'execution_implementations', None)):
            execution_selection = ExecutionSelectionInteractor()
            context = replace(context, execution_selection=execution_selection.selection(factory, context))
            port, snapshot, positions, capacities, receipt_mapper = execution_selection.build(factory, context)
        else:
            if (context.execution_selection is not None
                    or ExecutionSelectionInteractor().configuration(context).get('execution_selection') is not None):
                raise DriverLoadError('EXECUTION_SELECTION_PROVIDER_UNSUPPORTED')
            port, snapshot, positions, capacities, receipt_mapper = factory.build(context)
        if external_simulation and snapshot.mode != "simulation":
            port.close()
            raise ValueError("EXTERNAL_SIMULATION_REQUIRED")
        database = DatabaseConnection(context.database_path)
        connections = [database.open() for _ in range(8)]
        connections.append(DatabaseConnection(station_path).open())
        from .driver_framework.execution_mode import motion_state_database
        connections.append(DatabaseConnection(motion_state_database(station_path, snapshot.mode,
            context.execution_selection.simulator) if context.execution_selection else station_path).open())
        codec = RuntimeCheckpointCodecInteractor()
        task_repository = SqliteTaskRepository(connections[0])
        device = DeviceInteractor(SqliteDeviceRepository(connections[8], connections[1]), port, snapshot)
        from .program_manager.interactors.workspace import RunWorkspaceInteractor, WorkspaceCheckpointInteractor
        space = SpaceInteractor(
            SqliteSpaceRepository(connections[2]), positions, capacities, snapshot.labware_geometries,
            RunWorkspaceInteractor(task_repository, codec, strict=context.workspace_config_path is not None),
        )
        gateway = DriverGatewayInteractor(port, device, receipt_mapper)
        from .run_progress.execution import RunProgressExecution
        from .run_progress.repository import RunProgressRepository
        gateway.progress = RunProgressExecution(RunProgressRepository(connections[1]))
        transfer = TransferPreparationInteractor(space, device, gateway, snapshot.device_id, (CentrifugeTransferInteractor(), MagneticTransferInteractor()),
            preparation=PipettingExecutionPreparationInteractor(gateway),
            transfer_assessor=getattr(port, 'transfer_assessor', None))
        from .workspace_manager.repository import SqliteLabwarePositionRepository
        from .workspace_manager.interactors import LabwareMotionInteractor
        motion = LabwareMotionInteractor(SqliteLabwarePositionRepository(connections[9], connections[2],
            str(context.database_path.resolve())), space, snapshot, str(context.database_path.resolve()))
        device_processing = InstrumentPreparationFactory.build_processing(gateway, motion)
        processing = ProcessingPreparationInteractor(space, device, gateway, snapshot.device_id,
            devices=device_processing)
        from .program_manager.interactors.preflight import ProgramPreflightInteractor
        from .scheduler.conditions import ProcessingConditionProjectionInteractor
        condition_projection = ProcessingConditionProjectionInteractor(processing, space, snapshot, motion)
        preflight = ProgramPreflightInteractor(space, snapshot,
            {"Mutation": transfer, "env_hold": processing, "agit": processing, "sep": processing, "frac": processing},
            motion=motion, conditions=condition_projection)
        host = HostedRuntimeInteractor(processing_capabilities=snapshot.processing_capabilities, preflight=preflight, execution_mode=snapshot.mode)
        preparation = PreparationInteractor(host, self.build_workspace_catalog(context), WorkspaceCheckpointInteractor(codec))
        import os
        from .resource_manager.interactors import StationPathInteractor
        station_id = context.station_id or os.environ.get("CULSMA_OS_STATION_ID", "local")
        station_path = StationPathInteractor().database_path(context)
        station_repository = SqliteRunReservationRepository(DatabaseConnection(station_path).open(), station_path.with_suffix(".dispatch.lock"))
        usage = StationUsageInteractor(station_repository)
        evidence = EvidenceInteractor(
            SqliteEvidenceRepository(connections[4]),
            SqliteRunEventRepository(connections[7]),
            usage,
        )
        processing.evidence = evidence
        from .resource_manager.repository import SqliteSupplyLoadRepository
        consumables=ConsumableInteractor(device,evidence,SqliteSupplyLoadRepository(connections[8]))
        device.consumables=consumables
        resource = ResourceInteractor(
            SqliteResourceRepository(connections[3]),
            consumables,
        )
        state = RunStateInteractor(task_repository, host, evidence)
        tasks = TaskInteractor(task_repository, preparation, state)
        from .device_manager.instruments.sqlite_repository import LegacyRunMethodCheck
        gateway.legacy_method_selections = LegacyRunMethodCheck(context.database_path)
        material = MaterialInteractor(LocalMaterialRepository(connections[5]), codec)
        execution = ExecutionHostInteractor(tasks, host, state, material=material)
        operation_repository = SqliteOperationRepository(connections[6])
        from .scheduler.conditions import ProcessingConditionInteractor
        from .scheduler.interactors import MotionSchedulerInteractor
        motions = MotionSchedulerInteractor(motion, execution, gateway, resource, evidence, device, state,
            preparation=PlateTransportExecutionPreparationInteractor(gateway))
        conditions = ProcessingConditionInteractor(evidence, gateway, resource, motions,
            preparation=device_processing.preparers["magnetic_separation"])
        safety = RunSafetyInteractor(tasks, execution, evidence, material, conditions, motions)
        reservations = RunReservationInteractor(station_repository, safety, station_id,
            str(context.database_path.resolve()), snapshot, usage)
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
        from .program_manager.interactors.setup import RunSetupInteractor
        from .program_manager.interactors.setup_requirements import SetupRequirementsInteractor
        from .workspace_manager.interactors import WorkspacePlanningInteractor
        catalogue = port.describe_workspace() if snapshot.setup_required else None
        space.setup_addresses = ({(p['labware'], p['well']) for p in catalogue['locations']}
                                 if catalogue is not None else {(a.labware, a.well) for a in positions.values()})
        setup = RunSetupInteractor(SqliteRunSetupRepository(connections[0]), tasks, state, host, codec,
            SetupRequirementsInteractor(codec, device_processing), WorkspacePlanningInteractor(), catalogue, snapshot,
            reservations, evidence, space.workspaces, device)
        tasks.setup = setup
        gateway.setup = setup
        runs = RunSchedulerInteractor(tasks, execution, reservations, device, evidence)
        finalization = RunFinalizationInteractor(tasks, state, safety, reservations, conditions, resource, evidence)
        from .recovery_manager.cancellation import RunCancellationInteractor
        finalization.cancellation = RunCancellationInteractor(evidence, gateway)
        strategy = self.execution_strategy_factory(tasks, runs, operations)
        recovery = RecoveryInteractor(
            tasks, execution, evidence, material, state, resource, projection, logical, finalization, motions, strategy
        )
        lifecycle = LifecycleInteractor(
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
            execution_strategy=strategy, external_simulation=external_simulation,
        )
        report = RunReportInteractor(tasks, execution, material, setup, evidence=evidence)
        handoff = None
        if external_simulation:
            from .program_manager.interactors.external_simulation import ExternalSimulationHandoffInteractor
            from .program_manager.repositories.external_simulation import SqliteExternalSimulationRepository
            handoff = ExternalSimulationHandoffInteractor(
                SqliteExternalSimulationRepository(connections[0]), tasks, report, host, snapshot, station_id, space)
        client = CulsmaOSClient(tasks, lifecycle, execution, report, handoff)
        return OSApplication(
            OSRunHostInteractor(
                tasks, lifecycle, execution, material, connections, gateway,
                report
            ),
            client,
        )

    def build_resident_host(self, settings):
        from .lifecycle_manager.interactors import ResidentHostInteractor, ResidentStatusInteractor, ResidentConfigurationInteractor
        from .lifecycle_manager.repository import SqliteResidentConfigurationRepository
        from .program_manager.repositories.queue import SqliteRunQueueRepository
        from .program_manager.interactors.compilation import CompilationInteractor
        from .program_manager.interactors.resident import ResidentCommandInteractor
        from .program_manager.adapters.resident import ResidentSocketAdapter
        from dataclasses import replace
        connection = DatabaseConnection(settings.context.database_path).open()
        configuration = ResidentConfigurationInteractor(SqliteResidentConfigurationRepository(connection),connection)
        settings = replace(settings,context=configuration.restore(settings.context))
        status = ResidentStatusInteractor(settings.poll_interval)
        command_factory = ResidentCommandFactory(self)
        commands = command_factory.build(settings.context,status,configuration)
        return ResidentHostInteractor(settings,status,HostLeaseFactory().build(settings.context,settings.socket_path),
            commands,ResidentSocketAdapter(settings.socket_path,commands),ResidentWorkerFactory(self),configuration,command_factory)

    def build_hamilton_compiler(self):
        from culsma_driver_hamilton.assembly import build_transfer_compiler
        from .driver_framework.adapters.hamilton import HamiltonCompilationAdapter
        from .driver_framework.interactors import HamiltonCompilationInteractor

        return HamiltonCompilationInteractor(
            HamiltonCompilationAdapter(build_transfer_compiler())
        )

    def build_device_inspector(self, context):
        from .storage import ReadOnlyDatabaseSnapshot
        from .device_manager.repository import SqliteDeviceInspectionRepository
        from .device_manager.interactors import DeviceInspectionInteractor
        from .workspace_manager.repository import SqliteWorkspaceInspectionRepository
        from .workspace_manager.interactors import WorkspaceInspectionInteractor
        from .resource_manager.repository import SqliteResourceInspectionRepository
        from .resource_manager.interactors import ResourceInspectionInteractor, StationPathInteractor
        from .event_journal.repositories.inspection import SqliteEvidenceInspectionRepository
        from .event_journal.interactors.inspection import EvidenceInspectionInteractor
        local = ReadOnlyDatabaseSnapshot(context.database_path)
        station_path = StationPathInteractor().database_path(context)
        station = ReadOnlyDatabaseSnapshot(station_path)
        motion = station
        from .driver_framework.execution_mode import ExecutionSelectionInteractor, motion_state_database
        selection = context.execution_selection
        if selection is None and context.config_path is not None:
            factory = self.device_factory(context)
            if callable(getattr(factory, 'execution_implementations', None)):
                selection = ExecutionSelectionInteractor().selection(factory, context)
        if selection is not None:
            motion_path = motion_state_database(station_path, selection.mode, selection.simulator)
            if motion_path != station_path:
                motion = ReadOnlyDatabaseSnapshot(motion_path)
        return DeviceInspectionInteractor(SqliteDeviceInspectionRepository(station, local), local,
            WorkspaceInspectionInteractor(SqliteWorkspaceInspectionRepository(motion, local)),
            ResourceInspectionInteractor(SqliteResourceInspectionRepository(local, station), station),
            EvidenceInspectionInteractor(SqliteEvidenceInspectionRepository(local)), station_path, station,
            motion if motion is not station else None)

    def build_run_inspector(self, context):
        from .program_manager.interactors.control import RunInspectionInteractor
        from .program_manager.interactors.host import RunReportInteractor
        connections = [DatabaseConnection(context.database_path).open() for _ in range(2)]
        host = HostedRuntimeInteractor()
        repository = SqliteTaskRepository(connections[0])
        state = RunStateInteractor(repository, host, None)
        from .program_manager.interactors.workspace import WorkspaceCheckpointInteractor
        tasks = TaskInteractor(repository, PreparationInteractor(host, self.build_workspace_catalog(context),
            WorkspaceCheckpointInteractor(RuntimeCheckpointCodecInteractor())), state)
        execution = ExecutionHostInteractor(tasks, host, state)
        material = MaterialInteractor(LocalMaterialRepository(connections[1]), RuntimeCheckpointCodecInteractor())
        from .program_manager.repositories.setup import SqliteRunSetupRepository
        from .program_manager.interactors.setup import RunSetupInspectionInteractor
        report = RunReportInteractor(tasks, execution, material,
            RunSetupInspectionInteractor(SqliteRunSetupRepository(connections[0])))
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
        report.fault_reader = evidence.receipt_faults
        return RunInspectionInteractor(tasks, report, connections, evidence)

    def build_workspace_catalog(self, context):
        if context.workspace_config_path is None:
            return None
        from .program_manager.interactors.workspace import ProgramWorkspaceCatalogInteractor
        from .program_manager.repositories.workspace import FileWorkspaceCatalogRepository
        from .program_manager.interactors.compilation import CompilationInteractor
        from .workspace_manager.interactors import WorkspaceProfileInteractor
        return ProgramWorkspaceCatalogInteractor(FileWorkspaceCatalogRepository(context.workspace_config_path),
            CompilationInteractor(), WorkspaceProfileInteractor(), RuntimeCheckpointCodecInteractor())

    def build_run_controller(self):
        from .program_manager.interactors.control import RunControlInteractor
        return RunControlInteractor(self, HostOwnershipInteractor(HostLeaseFactory()))

    def build_setup_commands(self):
        from .program_manager.interactors.setup_command import RunSetupCommandInteractor
        return RunSetupCommandInteractor(self, HostOwnershipInteractor(HostLeaseFactory()))

    def build_program_runner(self):
        from .program_manager.interactors.command import ProgramRunInteractor

        from .program_manager.interactors.compilation import CompilationInteractor
        return ProgramRunInteractor(self, DriverLoaderInteractor(), CompilationInteractor(), HostOwnershipInteractor(HostLeaseFactory()))


class LanguageProgramExecutorFactory:
    def build(self):
        from .program_manager.interactors.language_entry import (
            LanguageProgramInteractor,
        )

        return LanguageProgramInteractor(OSApplicationFactory().build_program_runner())


class OpentronsProgramExecutorFactory:
    """Explicit OS-hosted CLI entry; the installed standalone plugin keeps its name."""
    def build(self):
        from .program_manager.interactors.language_entry import LanguageProgramInteractor
        return LanguageProgramInteractor(OSApplicationFactory().build_program_runner(),
                                         device_driver_name='opentrons-simulator')


class HostLeaseFactory:
    def build(self, context, socket_path=None):
        from .lifecycle_manager.repository import LocalHostLeaseRepository
        from .lifecycle_manager.interactors import HostLeasePathInteractor
        return LocalHostLeaseRepository(HostLeasePathInteractor().paths(context, socket_path))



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
        inspector = self.applications.build_run_inspector(context)
        queue = SqliteRunQueueRepository(inspector.tasks.repository.connection)
        from .program_manager.repositories.setup import SqliteRunSetupRepository
        from .program_manager.interactors.setup import RunSetupRequestInteractor
        setup_requests = RunSetupRequestInteractor(SqliteRunSetupRepository(inspector.tasks.repository.connection), inspector.tasks)
        from .workspace_manager.interactors import ConfiguredLayoutInteractor
        factory = self.applications.device_factory(context)
        layout_reader = getattr(factory, 'build_layout_reader', lambda: None)()
        layout = ConfiguredLayoutInteractor(layout_reader, configuration, context)
        from .workspace_manager.interactors import ResidentLabwareInteractor
        labware_editor = getattr(factory, 'build_labware_editor', lambda: None)()
        labware = ResidentLabwareInteractor(labware_editor, configuration, context) if labware_editor else None
        from .program_manager.interactors.setup import RunSetupPreviewInteractor
        from .program_manager.interactors.setup_requirements import SetupRequirementsInteractor
        from .workspace_manager.interactors import WorkspacePlanningInteractor
        workspace_reader = getattr(factory, 'build_workspace_reader', lambda: None)()
        setup_requests.setup_supported = workspace_reader is not None
        from .program_manager.interactors.setup_preflight import SetupProgramPreflightInteractor
        from .program_manager.providers import ProgramPreviewScopeFactory
        devices = self.applications.build_device_inspector(context)
        snapshot_reader = getattr(factory, 'build_configuration_snapshot_reader', lambda: None)()
        program_check = SetupProgramPreflightInteractor(devices, ProgramPreviewScopeFactory(), snapshot_reader, context.config_path)
        preview = RunSetupPreviewInteractor(workspace_reader,
            configuration, context, SetupRequirementsInteractor(RuntimeCheckpointCodecInteractor(), InstrumentPreparationFactory.build_processing()),
            WorkspacePlanningInteractor(), HostedRuntimeInteractor(), program_check)
        from .resource_manager.interactors import SupplyReplacementInteractor,StationPathInteractor
        from .resource_manager.repository import SqliteSupplyLoadRepository
        path=StationPathInteractor().database_path(context)
        supply_connection=DatabaseConnection(path).open()
        supply_guard=SqliteRunReservationRepository(DatabaseConnection(path).open(),path.with_suffix('.dispatch.lock'))
        replacement_port=getattr(factory,'build_consumable_replacement',lambda context:None)(context)
        supplies=SupplyReplacementInteractor(SqliteSupplyLoadRepository(supply_connection),supply_guard,replacement_port,devices)
        from .developer_tools.interactors import FaultTestInteractor
        test_port=getattr(factory,'build_fault_tests',lambda context:None)(context)
        fault_tests=FaultTestInteractor(test_port, NormalizedReceiptInteractor(getattr(test_port,'fault_mapper',None), fault_schema=2))
        from .device_manager.interactors import ResidentDeviceProfileInteractor
        from .device_manager.interactors import DeviceProfileInteractor
        from .driver_framework.interactors import DriverProfileInteractor
        profile_queries = ResidentDeviceProfileInteractor(DeviceProfileInteractor(DriverProfileInteractor()))
        from .lifecycle_manager.repository import SqliteWorkflowSimulationSettingRepository
        from .lifecycle_manager.interactors import WorkflowSimulationSettingInteractor
        from .developer_tools.adapters.workflow_readout import WorkflowReadoutSimulator
        from .program_manager.interactors.workflow_simulation import WorkflowSimulationInteractor
        workflow_planner = WorkflowSimulationInteractor(WorkflowReadoutSimulator())
        workflow = WorkflowSimulationSettingInteractor(SqliteWorkflowSimulationSettingRepository(
            supply_connection, context.driver_name))
        from .workspace_manager.floor_plan import StationFloorPlanInteractor
        from .workspace_manager.repositories.configuration import SqliteStationFloorPlanRepository
        from .device_manager.instruments.station_settings import ResidentInstrumentSettings
        instrument_editor = getattr(factory, 'build_instrument_settings', lambda: None)()
        instrument_settings = ResidentInstrumentSettings(instrument_editor, configuration, context)
        floor_plan = StationFloorPlanInteractor(SqliteStationFloorPlanRepository(supply_connection),
            configuration, context, snapshot_reader, instrument_settings)
        from .device_manager.interactors import StationCapabilitiesInteractor
        capabilities = StationCapabilitiesInteractor(context.driver_name, layout=layout_reader is not None,
            loading_plan=workspace_reader is not None, labware_editor=labware_editor is not None,
            simulated_tip_replacement=replacement_port is not None, fault_test=test_port is not None)
        from .lifecycle_manager.station_service import StationServiceRepository, StationServiceInteractor
        service_port = getattr(factory,'build_station_service',lambda context:None)(context)
        permission_port = getattr(factory, 'build_physical_permission', lambda context: None)(context)
        station_service = StationServiceInteractor(StationServiceRepository(supply_connection), service_port,
                                                   configuration, permission_port, run_evidence=inspector.evidence.execute,
                                                   native_debug_enabled=os.getenv("CULSMA_OS_NATIVE_DEBUG") == "1")
        return ResidentCommandInteractor(CompilationInteractor(),inspector.tasks,queue,inspector,
            HostedRuntimeInteractor(),RuntimeCheckpointCodecInteractor(),status,context,
            devices,configuration,setup_requests,layout,labware,preview,supplies,fault_tests,profile_queries,capabilities,workflow,workflow_planner,
            floor_plan=floor_plan, instrument_settings=instrument_settings, station_service=station_service)
