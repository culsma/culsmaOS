"""Create, revise, validate and export device configuration drafts."""
from culsma_os.auth.interactors import AuthorizedInteractor
from .revisions import ConfigurationDraftWriter
from .repository import StationConfigurationRepository
from .models import ConfigurationError, StationConfigurationRequest


class StationConfigurationInteractor(AuthorizedInteractor):
    required_capability = 'configuration:drafts'

    def __init__(self, tokens, repository: StationConfigurationRepository, profiles, execution_factory=None):
        super().__init__(tokens)
        self.repository, self.profiles = repository, profiles
        self.execution_factory = execution_factory

    def perform(self, request):
        import re
        if not isinstance(request,StationConfigurationRequest):
            raise ConfigurationError('CONFIGURATION_REQUEST_INVALID')
        if request.action in {'execution_options', 'select_execution'}:
            return self.execution_selection(request)
        if request.action == 'import_layout':
            return self.import_layout(request)
        if request.action == 'profiles':
            return self.profiles.describe()
        if request.action == 'list':
            return {'drafts':[draft.as_dict() for draft in self.repository.list()]}
        if request.action not in {'create','get','save','validate','export','export_layout'}:
            raise ConfigurationError('CONFIGURATION_ACTION_UNSUPPORTED')
        if request.action != 'create' and (not isinstance(request.draft_id,str)
                or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.draft_id) is None):
            raise ConfigurationError('CONFIGURATION_ID_INVALID')
        if (request.action in {'save','validate','export','export_layout'} or (request.action == 'get' and request.revision is not None)) and (type(request.revision) is not int or request.revision < 1):
            raise ConfigurationError('CONFIGURATION_REVISION_REQUIRED')
        if request.action in {'create','save'}:
            if (not isinstance(request.title,str) or not 1 <= len(request.title.strip()) <= 120
                    or not isinstance(request.driver,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,100}',request.driver) is None
                    or not isinstance(request.configuration,dict)):
                raise ConfigurationError('CONFIGURATION_DRAFT_INVALID')
            existing = request.action == 'save'
            draft = ConfigurationDraftWriter(self.repository).save(
                title=request.title.strip(), driver=request.driver, configuration=request.configuration,
                draft_id=request.draft_id if existing else None, revision=request.revision if existing else 0)
            return {'draft': draft.as_dict()}
        record = self.repository.get(request.draft_id,request.revision).as_dict()
        if request.action == 'get':
            return {'draft':record}
        current = self.repository.get(request.draft_id)
        if current.revision != request.revision:
            raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT','conflict')
        validation = self.profiles.validate(record['driver'],record['configuration'])
        result = {'draft_id':record['draft_id'],'revision':record['revision'],
                  'fingerprint':record['fingerprint'],'validation':validation,'activation':'not_applied'}
        if request.action in {'export','export_layout'}:
            if not validation['valid']:
                raise ConfigurationError('CONFIGURATION_EXPORT_INVALID')
            result['configuration'] = record['configuration']
        if request.action == 'export_layout':
            export = getattr(self.profiles, 'export_layout', None)
            try:
                artifact = export(record['driver'], record['configuration']) if callable(export) else None
            except ValueError as error:
                raise ConfigurationError(getattr(error, 'code', 'CONFIGURATION_LAYOUT_EXPORT_FAILED')) from error
            if artifact is None:
                raise ConfigurationError('CONFIGURATION_LAYOUT_EXPORT_UNAVAILABLE')
            result['layout_artifact'] = artifact
        return result


    def execution_selection(self, request):
        from types import SimpleNamespace
        from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor, ExecutionSelection
        if not isinstance(request.draft_id, str) or type(request.revision) is not int or request.revision < 1:
            raise ConfigurationError('CONFIGURATION_REVISION_REQUIRED')
        record = self.repository.get(request.draft_id, request.revision).as_dict()
        try:
            if self.execution_factory is None:
                raise ConfigurationError('EXECUTION_SELECTION_PROVIDER_UNAVAILABLE')
            factory = self.execution_factory(record['driver'])
            choices = ExecutionSelectionInteractor()
            if request.action == 'execution_options':
                current = choices.selection(factory, SimpleNamespace(execution_selection=None), record['configuration'])
                return {'selected': current.as_record(),
                        'implementations': [v.describe() for v in choices.implementations(factory)]}
            selection = ExecutionSelection.from_record(request.configuration)
            if self.repository.get(request.draft_id).revision != request.revision:
                raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT', 'conflict')
            current = choices.selection(factory, SimpleNamespace(execution_selection=None), record['configuration'])
            if selection == current:
                choices.select(factory, selection)
                return {'draft': record}
            configuration = choices.prepare_configuration(factory, record['configuration'], selection)
            return self.perform(StationConfigurationRequest('save', record['draft_id'], request.revision,
                                record['title'], record['driver'], configuration))
        except ConfigurationError:
            raise
        except ValueError as error:
            raise ConfigurationError(str(error)) from error


    def import_layout(self, request):
        import re
        if not isinstance(request.driver,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,100}',request.driver) is None:
            raise ConfigurationError('CONFIGURATION_DRIVER_INVALID')
        try:
            result = self.profiles.import_layout(request.driver,request.layout_source)
        except ValueError as error:
            raise ConfigurationError(getattr(error,'code','CONFIGURATION_LAYOUT_IMPORT_FAILED')) from error
        if result is None:
            raise ConfigurationError('CONFIGURATION_LAYOUT_IMPORT_UNAVAILABLE')
        return {'driver':request.driver,'import_report':result}


class ConfigurationDraftInteractor:
    def __init__(self, repository: StationConfigurationRepository, profiles):
        self.repository, self.profiles = repository, profiles

    def read_for_instrument_profiles(self, draft_id, revision):
        import re
        if (not isinstance(draft_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', draft_id) is None
                or type(revision) is not int or revision < 1):
            raise ConfigurationError('CONFIGURATION_REQUEST_INVALID')
        return self.repository.get(draft_id, revision).as_dict()

    def validated(self, draft_id, revision):
        import re
        if (not isinstance(draft_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',draft_id) is None
                or type(revision) is not int or revision < 1):
            raise ConfigurationError('CONFIGURATION_REQUEST_INVALID')
        draft = self.repository.get(draft_id).as_dict()
        if draft['revision'] != revision:
            raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT','conflict')
        profile = next((p for p in self.profiles.describe()['profiles'] if p['driver'] == draft['driver']), None)
        if profile is not None and profile.get('activation_supported') is False:
            raise ConfigurationError('CONFIGURATION_OFFLINE_ONLY')
        if not self.profiles.validate(draft['driver'],draft['configuration'])['valid']:
            raise ConfigurationError('CONFIGURATION_ACTIVATION_INVALID')
        return draft
