"""Save a proposed layout change for explicit activation."""
import re
from culsma_os.auth.interactors import AuthorizedInteractor
from .revisions import ConfigurationDraftWriter
from .models import LabwareRequest, ConfigurationError


class LabwareConfigurationInteractor(AuthorizedInteractor):
    required_capability = 'configuration:drafts'

    def __init__(self, tokens, repository, resident):
        super().__init__(tokens)
        self.repository, self.resident = repository, resident

    def perform(self, request):
        if (not isinstance(request, LabwareRequest) or request.action not in {'catalogue','prepare'}
                or not isinstance(request.expected_fingerprint, str)
                or re.fullmatch(r'[a-f0-9]{64}', request.expected_fingerprint) is None
                or request.action == 'catalogue' and request.change is not None
                or request.action == 'prepare' and (not isinstance(request.change, dict)
                    or set(request.change) - {'action','target','model','name'}
                    or not {'action','target'} <= set(request.change)
                    or any(not isinstance(v, str) or not 1 <= len(v) <= 256 for v in request.change.values()))):
            raise ConfigurationError('LABWARE_REQUEST_INVALID')
        try:
            result = self.resident.execute({'action': 'labware-' + request.action,
                'configuration_fingerprint': request.expected_fingerprint, 'labware_change': request.change})
        except OSError as error:
            raise ConfigurationError('LABWARE_HOST_UNAVAILABLE', 'unavailable') from error
        except ValueError as error:
            code = str(error)
            if re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', code) is None:
                code = 'LABWARE_CHANGE_REJECTED'
            raise ConfigurationError(code, 'conflict') from error
        if result.get('configuration_fingerprint') != request.expected_fingerprint:
            raise ConfigurationError('HOST_CONFIGURATION_STALE', 'conflict')
        if request.action == 'catalogue':
            return {'catalogue': result['catalogue'], 'configuration_fingerprint': request.expected_fingerprint}
        draft = ConfigurationDraftWriter(self.repository).save(
            title='Workstation layout change', driver=result['driver'], configuration=result['configuration'],
            size_error='LABWARE_CONFIGURATION_TOO_LARGE').as_dict()
        return {'draft': {key: draft[key] for key in ('draft_id','revision','fingerprint','title','driver')},
                'layout': result['layout'], 'expected_fingerprint': request.expected_fingerprint,
                'activation': 'not_applied', 'physical_observation': False, 'impact': result.get('impact',[])}
