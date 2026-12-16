from culsma_os.auth.interactors import AuthorizedInteractor


class WorkflowSimulationSetting:
    def __init__(self, repository):
        self.repository = repository

    def status(self):
        return self.repository.read()

    def update(self, enabled, revision):
        if type(enabled) is not bool or type(revision) is not int or revision < 0:
            raise ValueError("WORKFLOW_SIMULATION_SETTING_INVALID")
        return self.repository.update(enabled, revision)


class ConsoleWorkflowSimulationSetting(AuthorizedInteractor):
    required_capability = "configuration:activate"

    def __init__(self, tokens, resident):
        super().__init__(tokens)
        self.resident = resident

    def perform(self, request):
        from ..models import WorkflowSimulationSettingRequest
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
