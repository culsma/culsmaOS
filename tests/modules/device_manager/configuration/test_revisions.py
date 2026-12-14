import pytest

from culsma_os.device_manager.configuration.models import ConfigurationError
from culsma_os.device_manager.configuration.repository import SqliteStationConfigurationRepository
from culsma_os.device_manager.configuration.revisions import ConfigurationDraftWriter


def test_revisions_preserve_old_content_and_check_the_expected_revision(tmp_path):
    repo = SqliteStationConfigurationRepository(tmp_path / 'drafts.sqlite')
    writer = ConfigurationDraftWriter(repo)
    options = dict(title='layout', driver='test')
    original = {'b': [2], 'a': 1}
    first = writer.save(**options, configuration=original)
    original['b'].clear()
    second = writer.save(**options, draft_id=first.draft_id, revision=1, configuration={'a': 1, 'b': [2]})
    assert first.fingerprint == second.fingerprint
    assert second.revision == 2 and repo.get(first.draft_id, 1).as_dict()['configuration']['b'] == [2]
    with pytest.raises(ConfigurationError, match='CONFIGURATION_REVISION_CONFLICT'):
        writer.save(**options, draft_id=first.draft_id, revision=1, configuration=original)


def test_invalid_drafts_are_never_written(tmp_path):
    repo = SqliteStationConfigurationRepository(tmp_path / 'drafts.sqlite')
    writer = ConfigurationDraftWriter(repo)
    with pytest.raises(ConfigurationError, match='CONFIGURATION_JSON_INVALID'):
        writer.save(title='layout', driver='test', configuration={'x': float('nan')})
    with pytest.raises(ConfigurationError, match='LABWARE_CONFIGURATION_TOO_LARGE'):
        writer.save(title='layout', driver='test', configuration={'data': 'x' * 1048576},
                    size_error='LABWARE_CONFIGURATION_TOO_LARGE')
    assert not repo.path.exists()
