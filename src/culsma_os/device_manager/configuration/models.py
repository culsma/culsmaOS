"""Device configuration requests and immutable revisions."""
from dataclasses import dataclass


@dataclass(frozen=True)
class StationConfigurationRequest:
    action: str
    draft_id: str | None = None
    revision: int | None = None
    title: str | None = None
    driver: str | None = None
    configuration: dict | None = None
    layout_source: dict | None = None


class ConfigurationError(ValueError):
    def __init__(self, code, kind='invalid_request', *, diagnostics=()):
        self.diagnostics = tuple(diagnostics)
        super().__init__(code)
        self.code, self.kind = code, kind


@dataclass(frozen=True)
class StationConfigurationDraft:
    draft_id: str
    revision: int
    title: str
    driver: str
    fingerprint: str
    configuration_json: str

    @classmethod
    def from_record(cls, record):
        import json
        return cls(record['draft_id'],record['revision'],record['title'],record['driver'],
                   record['fingerprint'],json.dumps(record['configuration'],allow_nan=False))

    def as_dict(self):
        import json
        return {'draft_id':self.draft_id,'revision':self.revision,'title':self.title,
                'driver':self.driver,'fingerprint':self.fingerprint,
                'configuration':json.loads(self.configuration_json)}


@dataclass(frozen=True)
class LabwareRequest:
    action: str
    expected_fingerprint: str
    change: dict | None = None
