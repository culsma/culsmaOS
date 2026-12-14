"""One write path for device, labware and instrument configuration drafts."""
import hashlib
import json
from uuid import uuid4

from .models import ConfigurationError


class ConfigurationDraftWriter:
    """Save an immutable revision without activating it or changing registered positions."""

    def __init__(self, repository):
        self.repository = repository

    def save(self, *, title, driver, configuration, draft_id=None, revision=0,
             size_error='CONFIGURATION_TOO_LARGE'):
        try:
            encoded = json.dumps(configuration, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        except (ValueError, TypeError, RecursionError):
            raise ConfigurationError('CONFIGURATION_JSON_INVALID') from None
        if len(encoded) > 1024 * 1024:
            raise ConfigurationError(size_error)
        value = {'title': title, 'driver': driver, 'configuration': json.loads(encoded),
                 'fingerprint': hashlib.sha256(encoded).hexdigest()}
        if draft_id is None:
            draft_id = str(uuid4())
        else:
            self.repository.get(draft_id)
        return self.repository.save(draft_id, revision, value)
