"""Composition only; device workers and configuration application stay resident-owned."""
from pathlib import Path
from culsma_os.bootstrap import OSApplicationFactory
import hashlib
from culsma_os.console_interaction.interactors import ViewStateReadInteractor, ViewRequestInteractor, RendererSessionInteractor
from culsma_os.console_interaction.repository import SqliteViewInteractionRepository
from culsma_os.auth.interactors import TokenInteractor
from culsma_os.auth.repository import SessionCredentialRepository
from culsma_os.program_manager.adapters.resident import ResidentClientAdapter
from culsma_os.program_manager.interactors.console import ConsoleCommandInteractor
from culsma_os.program_manager.interactors.console_session import ConsoleSessionInteractor
from culsma_os.workspace_manager.interactors import StationConfigurationInteractor, ProgramBindingInteractor, ConfigurationDraftInteractor
from culsma_os.workspace_manager.repositories.configuration import SqliteStationConfigurationRepository
from culsma_os.device_manager.interactors import DeviceProfileInteractor
from culsma_os.driver_framework.interactors import DriverProfileInteractor
from culsma_os.program_manager.interactors.console_program import ConsoleProgramInteractor
from culsma_os.program_manager.interactors.source import ProgramSourceInteractor
from culsma_os.program_manager.interactors.compilation import CompilationInteractor
from culsma_os.program_manager.interactors.semantics import HostedRuntimeInteractor
from culsma_os.program_manager.repositories.sources import FileProgramSourceRepository
from culsma_os.lifecycle_manager.interactors import ConsoleActivationInteractor
from .adapters.http import ConsoleHTTPServer
from culsma_os.program_manager.interactors.setup_interaction import SetupInteractionInteractor, SetupConfirmationInteractor, AutomationObservationInteractor


class ConsoleApplicationFactory:
    def build_instrument_profiles(self, settings, tokens, repository):
        from culsma_os.device_manager.instruments.profile_api import InstrumentProfileInteractor
        from culsma_os.device_manager.instruments.sqlite_repository import FileModuleProfileRepository
        from culsma_os.driver_framework.interactors import DriverInstrumentMethodInteractor
        configuration_profiles = DeviceProfileInteractor(DriverProfileInteractor())
        drafts = ConfigurationDraftInteractor(repository, configuration_profiles)
        path = (settings.drafts_path or Path('run-artifacts/console/drafts.sqlite3')).with_suffix('.instrument-profiles.sqlite3')
        return InstrumentProfileInteractor(tokens, drafts, DriverInstrumentMethodInteractor(), FileModuleProfileRepository(path))

    def build_station_selection(self, settings, tokens):
        import os
        import json
        path=os.environ.get('CULSMA_OS_STATION_SELECTION_FILE')
        if path is None:
            return None
        from culsma_os.lifecycle_manager.repository import FileStationSelectionRepository
        from culsma_os.lifecycle_manager.interactors import StationSelectionInteractor
        catalogue=json.loads(os.environ['CULSMA_OS_STATION_PROFILES'])
        repository=FileStationSelectionRepository(Path(path),catalogue,catalogue[0]['id'])
        return StationSelectionInteractor(tokens,repository,os.environ['CULSMA_OS_PRODUCT_PROFILE'],
            ConsoleCommandInteractor(ResidentClientAdapter(settings.socket_path,timeout=3)))

    def build_view_interaction(self, settings, tokens, observation, documents=None):
        path = settings.view_store_path or settings.socket_path.with_name(settings.socket_path.name + '.views.sqlite3')
        station_id = hashlib.sha256(str(settings.socket_path.resolve()).encode()).hexdigest()
        repository = SqliteViewInteractionRepository(path, station_id)
        return (ViewStateReadInteractor(tokens, repository),
                ViewRequestInteractor(tokens, repository, observation, documents=documents),
                RendererSessionInteractor(tokens, repository))

    def observe_operations(self, settings, application):
        from culsma_os.console_interaction.interactors import ConsoleActivityInteractor
        path = settings.view_store_path or settings.socket_path.with_name(settings.socket_path.name + '.views.sqlite3')
        station_id = hashlib.sha256(str(settings.socket_path.resolve()).encode()).hexdigest()
        observer = ConsoleActivityInteractor(SqliteViewInteractionRepository(path, station_id))
        for name in ('configuration','bindings','activation','programs','setup','setup_confirmation','setup_commands','labware','file_workspace','instrument_profiles','station_service','software_updates','workspace_state'):
            owner=getattr(application,name,None)
            if owner is not None:
                owner.observer=observer
        return application

    def build_desktop(self, settings, executable, resident_command=None, log_path=None, *, remote_grants=None):
        from .interactors import ConsoleApplicationLifecycleInteractor
        from .adapters.desktop import NativeConsoleProcessAdapter, ResidentProcessAdapter
        from dataclasses import replace
        server = self.build(replace(settings,serve_frontend=False))
        if remote_grants is not None:
            from culsma_os.remote_access.desktop import DesktopRemoteAccess

            server.remote_access = DesktopRemoteAccess(server.sessions.tokens, settings, 'desktop', remote_grants)
        return ConsoleApplicationLifecycleInteractor(server, server.sessions, NativeConsoleProcessAdapter(executable),
            ResidentProcessAdapter(resident_command, log_path, Path(log_path).parent/'stations') if resident_command else None)

    def installation_root(self,settings):
        from culsma_os.file_system.interactors import UserWorkspaceRootInteractor
        return settings.file_root or UserWorkspaceRootInteractor().resolve(settings.home_path)

    def installation_source(self,settings):
        return ProgramSourceInteractor(FileProgramSourceRepository(self.installation_root(settings),
            (settings.program_store or Path('run-artifacts/console/programs'))/'installation',selected_only=True),
            CompilationInteractor(),HostedRuntimeInteractor(),selected_only=True)

    def build_document_query(self,source):
        from culsma_os.file_system.interactors import DocumentInspectionInteractor
        from culsma_os.file_system.repository import LocalFileWorkspaceRepository
        return DocumentInspectionInteractor(LocalFileWorkspaceRepository(source.sources.root)) if source.sources.root is not None else None

    def build_workspace(self,tokens,source):
        from culsma_os.file_system.interactors import FileWorkspaceInteractor
        from culsma_os.file_system.repository import LocalFileWorkspaceRepository
        return FileWorkspaceInteractor(tokens,LocalFileWorkspaceRepository(source.sources.root)) if source.sources.root is not None else None

    def build_files(self,settings,tokens,source):
        from culsma_os.file_system.interactors import FileReadInteractor
        from culsma_os.file_system.repository import LocalFileReadRepository
        return FileReadInteractor(tokens,LocalFileReadRepository({'installation':self.installation_root(settings),
            'programs':source.sources.root},(source.sources.store,),home=self.installation_root(settings)),source.sources.root)

    def build(self, settings):
        tokens = TokenInteractor(SessionCredentialRepository())
        repository = SqliteStationConfigurationRepository(settings.drafts_path or Path('run-artifacts/console/drafts.sqlite3'))
        profiles = DeviceProfileInteractor(DriverProfileInteractor())
        source = ProgramSourceInteractor(FileProgramSourceRepository(settings.program_root,
            settings.program_store or Path('run-artifacts/console/programs'), settings.home_path),CompilationInteractor(),HostedRuntimeInteractor())
        from culsma_os.workspace_manager.interactors import LabwareConfigurationInteractor
        from culsma_os.workspace_manager.supply_replacement import SupplyInteractionInteractor
        from culsma_os.workspace_manager.operator_requests import ConsoleWorkspaceStateInteractor
        from culsma_os.developer_tools.interactors import DeveloperTestInteractor
        from culsma_os.lifecycle_manager.interactors import ConsoleWorkflowSimulationSettingInteractor
        from culsma_os.workspace_manager.floor_plan import ConsoleFloorPlanInteractor
        from culsma_os.device_manager.instruments.station_settings import ConsoleInstrumentSettings
        return self.observe_operations(settings, ConsoleHTTPServer(settings, ConsoleCommandInteractor(ResidentClientAdapter(settings.socket_path,timeout=3)),
            StationConfigurationInteractor(tokens,repository,profiles,OSApplicationFactory().execution_factory),ConsoleSessionInteractor(tokens),
            ConsoleProgramInteractor(tokens,source,ResidentClientAdapter(settings.socket_path,timeout=10),{"installation":self.installation_source(settings)}),
            ProgramBindingInteractor(tokens,repository,profiles,source),
            ConsoleActivationInteractor(tokens,ConfigurationDraftInteractor(repository,profiles),ResidentClientAdapter(settings.socket_path,timeout=10)),
            SetupInteractionInteractor(tokens,ResidentClientAdapter(settings.socket_path,timeout=10)),
            SetupConfirmationInteractor(tokens,ResidentClientAdapter(settings.socket_path,timeout=10)),
            LabwareConfigurationInteractor(tokens,repository,ResidentClientAdapter(settings.socket_path,timeout=10)),
            *self.build_view_interaction(settings,tokens,ConsoleCommandInteractor(ResidentClientAdapter(settings.socket_path,timeout=3)), self.build_document_query(source)),
            supplies=SupplyInteractionInteractor(tokens,ResidentClientAdapter(settings.socket_path,timeout=10)),
            workspace_state=ConsoleWorkspaceStateInteractor(tokens,ResidentClientAdapter(settings.socket_path,timeout=10)),
            file_reads=self.build_files(settings,tokens,source),
            file_workspace=self.build_workspace(tokens,source),
            developer_tests=DeveloperTestInteractor(tokens,ResidentClientAdapter(settings.socket_path,timeout=10)),
            instrument_profiles=self.build_instrument_profiles(settings,tokens,repository),
            workflow_simulation=ConsoleWorkflowSimulationSettingInteractor(
                tokens, ResidentClientAdapter(settings.socket_path,timeout=10)),
            instrument_settings=ConsoleInstrumentSettings(tokens, repository, ResidentClientAdapter(settings.socket_path,timeout=10)),
            floor_plan=ConsoleFloorPlanInteractor(tokens, ResidentClientAdapter(settings.socket_path,timeout=10))))

    def build_mcp(self, settings, profiles=None, *, tokens=None):
        from culsma_os.lifecycle_manager.console_service import ConsoleStationServiceInteractor
        from culsma_os.lifecycle_manager.interactors import ConsoleWorkflowSimulationSettingInteractor
        from .adapters.mcp import MCPServerAdapter
        from .interactors import MCPHostInteractor
        if tokens is None:
            tokens = TokenInteractor(SessionCredentialRepository())
        resident = ResidentClientAdapter(settings.socket_path, timeout=10)
        source = ProgramSourceInteractor(FileProgramSourceRepository(settings.program_root,
            settings.program_store or Path('run-artifacts/console/programs'), settings.home_path), CompilationInteractor(), HostedRuntimeInteractor())
        view_reads, view_requests, _ = self.build_view_interaction(settings,tokens,ConsoleCommandInteractor(resident),self.build_document_query(source))
        from culsma_os.workspace_manager.supply_replacement import SupplyInteractionInteractor
        from culsma_os.workspace_manager.operator_requests import ConsoleWorkspaceStateInteractor
        repository = SqliteStationConfigurationRepository(settings.drafts_path or Path('run-artifacts/console/drafts.sqlite3'))
        from culsma_os.device_manager.interactors import RemoteDeviceProfileInteractor
        profiles = profiles or RemoteDeviceProfileInteractor(resident)
        from culsma_os.workspace_manager.interactors import LabwareConfigurationInteractor
        from culsma_os.developer_tools.interactors import DeveloperTestInteractor
        import os
        from culsma_os.software_updates.adapters import SoftwareUpdateInteractor
        update_root = os.environ.get('CULSMA_OS_UPDATE_ROOT')
        updates = SoftwareUpdateInteractor(tokens, update_root, source.sources.root) if update_root and source.sources.root is not None else None
        bridge = MCPServerAdapter(SetupInteractionInteractor(tokens,resident),
            ConsoleProgramInteractor(tokens,source,resident,{"installation":self.installation_source(settings)}),
            AutomationObservationInteractor(tokens,ConsoleCommandInteractor(resident)),view_reads,view_requests,SupplyInteractionInteractor(tokens,resident),self.build_files(settings,tokens,source),file_workspace=self.build_workspace(tokens,source),
            configuration=StationConfigurationInteractor(tokens,repository,profiles,OSApplicationFactory().execution_factory),
            bindings=ProgramBindingInteractor(tokens,repository,profiles,source),
            activation=ConsoleActivationInteractor(tokens,ConfigurationDraftInteractor(repository,profiles),resident),
            labware=LabwareConfigurationInteractor(tokens,repository,resident),
            developer_tests=DeveloperTestInteractor(tokens,resident),
            station_selection=self.build_station_selection(settings,tokens),
            instrument_profiles=self.build_instrument_profiles(settings,tokens,repository),
            workflow_simulation=ConsoleWorkflowSimulationSettingInteractor(tokens,resident),
            station_service=ConsoleStationServiceInteractor(tokens,resident),
            setup_confirmation=SetupConfirmationInteractor(tokens,resident), software_updates=updates,
            workspace_state=ConsoleWorkspaceStateInteractor(tokens,resident))
        return MCPHostInteractor(tokens,self.observe_operations(settings,bridge))
