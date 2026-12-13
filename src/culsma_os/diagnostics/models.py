"""Immutable descriptions and occurrences. No device, storage or retry authority."""
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class DiagnosticDefinitionProvider(Protocol):
    """Optional metadata capability independent of the legacy fault port."""

    def diagnostic_definitions(self) -> dict: ...


class OperationKind(StrEnum):
    STATE_UPDATE = 'state_update'
    STATE_READ = 'state_read'
    DEVICE_PREPARE = 'device_prepare'
    DEVICE_EXECUTE = 'device_execute'


class EvidenceBasis(StrEnum):
    INSTALLED_GEOMETRY = 'installed_geometry'
    DECLARED_STATE = 'declared_state'
    DEVICE_RECEIPT = 'device_receipt'
    TRANSPORT_OBSERVATION = 'transport_observation'


class Recovery(StrEnum):
    CORRECT_INPUT = 'correct_input'
    UPDATE_STOCK = 'update_stock'
    REPREPARE = 'reprepare'
    INSPECT_ATTEMPT = 'inspect_attempt'
    CHECK_CONNECTION = 'check_connection'
    REVIEW_STATE = 'review_state'


class Phase(StrEnum):
    VALIDATE = 'validate'
    PREPARE = 'prepare'
    EXECUTE = 'execute'
    ANALYZE = 'analyze'


class ExecutionState(StrEnum):
    NOT_STARTED = 'not_started'
    PARTIAL = 'partial'
    UNKNOWN = 'unknown'


@dataclass(frozen=True)
class DiagnosticDefinition:
    namespace: str
    code: str
    owner: str
    operations: tuple[OperationKind, ...]
    basis: EvidenceBasis
    recovery: tuple[Recovery, ...]
    fields: tuple[tuple[str, str], ...] = ()
    revision: int = 1


@dataclass(frozen=True)
class DiagnosticContext:
    operation: OperationKind
    phase: Phase
    execution_state: ExecutionState
    request_id: str | None = None

    @classmethod
    def workspace(cls, request):
        data = request if isinstance(request, dict) else {}
        operation = (OperationKind.STATE_READ if data.get('action') in ('read', 'status')
                     else OperationKind.STATE_UPDATE)
        key = data.get('request_id')
        return cls(operation, Phase.VALIDATE, ExecutionState.NOT_STARTED,
                   key if isinstance(key, str) and len(key) <= 128 else None)


@dataclass(frozen=True)
class Diagnostic:
    definition: DiagnosticDefinition
    context: DiagnosticContext
    facts: tuple[tuple[str, object], ...]
    cause_type: str | None = None
    reporting_issues: tuple[str, ...] = ()


class DiagnosticError(ValueError):
    def __init__(self, diagnostic: Diagnostic, document: dict):
        super().__init__(diagnostic.definition.code)
        self.code = diagnostic.definition.code
        self.diagnostic = diagnostic
        self.diagnostics = (document,)
