"""MCP and CLI entrances into the same staged-update use case."""
from pathlib import Path
from typing import Any
from culsma_os.auth.interactors import AuthorizedInteractor
from .repository import SoftwareUpdates


class SoftwareUpdateError(ValueError):
    kind = 'software_update'

    def __init__(self, message):
        super().__init__(message)
        self.code = message


class SoftwareUpdateInteractor(AuthorizedInteractor):
    required_capability = 'software:update'

    def __init__(self, tokens, root, workspace):
        super().__init__(tokens)
        self.updates = SoftwareUpdates(root)
        self.workspace = Path(workspace).resolve()

    def perform(self, request):
        try:
            return self.apply_update_request(request)
        except (ValueError, OSError, KeyError) as error:
            raise SoftwareUpdateError(str(error)) from error

    def apply_update_request(self, request):
        action = request['action']
        if action == 'status':
            return self.updates.status()
        if action == 'stage':
            manifest = (self.workspace / request['manifest_path']).resolve()
            if not manifest.is_relative_to(self.workspace):
                raise ValueError('UPDATE_MANIFEST_OUTSIDE_WORKSPACE')
            return self.updates.stage(manifest, request['expected_generation'])
        if action == 'select':
            return self.updates.select(request['generation'], request['expected_generation'])
        if action == 'rollback':
            return self.updates.rollback(request['expected_generation'])
        raise ValueError('UPDATE_ACTION_INVALID')


class MCPSoftwareUpdateTools:
    def software_update_status(self) -> dict[str, Any]:
        """Show selected and running Python component versions; selection is not activation."""
        return self.software_updates.execute(self.raw_credential, {'action': 'status'})

    def stage_software_update(self, manifest_path: str, expected_generation: str | None = None) -> dict[str, Any]:
        """Validate and stage uploaded release wheels from a workspace manifest. No hardware commands, OS reinstall, network installs or active-code replacement."""
        return self.software_updates.execute(self.raw_credential, {
            'action': 'stage', 'manifest_path': manifest_path, 'expected_generation': expected_generation})

    def select_software_update(self, generation: str, expected_generation: str | None = None) -> dict[str, Any]:
        """Select a staged component set for the next application start; running tasks keep their loaded code. Restart separately after finishing current work."""
        return self.software_updates.execute(self.raw_credential, {
            'action': 'select', 'generation': generation, 'expected_generation': expected_generation})

    def rollback_software_update(self, expected_generation: str) -> dict[str, Any]:
        """Select the preceding package set for the next application start; retains protocols, configuration and evidence."""
        return self.software_updates.execute(self.raw_credential, {
            'action': 'rollback', 'expected_generation': expected_generation})
