"""Route workstation console requests before opening any write repositories."""
import re
from culsma_os.auth.interactors import AuthorizedInteractor
from culsma_os.diagnostics.definitions.workspace import WorkspaceCode
from culsma_os.diagnostics.models import DiagnosticContext
from culsma_os.diagnostics.reporting import DiagnosticReporter
from culsma_os.device_manager.configuration.models import ConfigurationError
from .state.update import ManualWorkspaceUpdate


class WorkspaceRequest:
    @staticmethod
    def validate(request):
        action = request.get('action') if isinstance(request, dict) else None
        if action == 'read' and set(request) == {'action'}:
            return
        if (action == 'status' and set(request) == {'action', 'request_id'}
                and isinstance(request['request_id'], str) and request['request_id']):
            return
        ManualWorkspaceUpdate.validate_request(request)


class ConsoleWorkspaceStateInteractor(AuthorizedInteractor):
    required_capability = 'configuration:activate'

    def __init__(self, tokens, resident):
        super().__init__(tokens)
        self.resident = resident

    def perform_authorized(self, caller, request):
        try:
            WorkspaceRequest.validate(request)
            return self.resident.execute({'action': 'workspace-state', 'workspace_state_request': request,
                                          'workspace_state_origin': caller.subject})
        except (OSError, ValueError) as error:
            if isinstance(error, OSError):
                code, kind = WorkspaceCode.UPDATE_HOST_UNAVAILABLE.value, 'unavailable'
            else:
                code = str(error)
                if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', code):
                    code = WorkspaceCode.UPDATE_REJECTED.value
                kind = 'conflict'
            documents = getattr(error, 'diagnostics', ())
            if not documents:
                reporter = DiagnosticReporter()
                diagnostic = reporter.from_exception(error, context=DiagnosticContext.workspace(request), fallback=code)
                documents = (reporter.safe_document(diagnostic),)
            raise ConfigurationError(code, kind, diagnostics=documents) from error


class ResidentWorkspaceStateInteractor:
    """Use the resident's selected station and mode; open no device connection."""
    def __init__(self, current_device, state, guard):
        self.current_device, self.state, self.guard = current_device, state, guard

    def execute(self, request, origin, require_idle):
        context = DiagnosticContext.workspace(request)
        snapshot = self.current_device()
        if snapshot is None:
            raise DiagnosticReporter().error(WorkspaceCode.DEVICE_UNAVAILABLE, context=context)
        WorkspaceRequest.validate(request)
        if request['action'] == 'read':
            return self.state.editor(snapshot, require_idle)
        if request['action'] == 'status':
            with self.guard.guard():
                receipt = self.state.update_receipt(request['request_id'], snapshot)
            if receipt is None:
                raise DiagnosticReporter().error(WorkspaceCode.UPDATE_NOT_FOUND, context=context)
            return receipt
        return self.state.update(snapshot, request, origin, self.guard, require_idle)
