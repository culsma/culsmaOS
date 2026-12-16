from culsma_os.auth.interactors import AuthorizedInteractor


class ConsoleConfigurationActivation(AuthorizedInteractor):
    required_capability = 'configuration:activate'

    def __init__(self, tokens, drafts, resident):
        super().__init__(tokens)
        self.drafts, self.resident = drafts, resident

    def perform(self, request):
        import re
        from ..models import ConsoleActivationRequest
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
