"""Diagnostic conversion is observational. It cannot change a business outcome."""
from dataclasses import asdict
import json

from .catalog import DiagnosticCatalog
from .models import (Diagnostic, DiagnosticContext, DiagnosticDefinition, DiagnosticDefinitionProvider, DiagnosticError,
                     EvidenceBasis, ExecutionState, OperationKind, Phase)


class DiagnosticReporter:
    def __init__(self, provider: DiagnosticDefinitionProvider | None = None):
        self.catalog = DiagnosticCatalog()
        self.namespace = None
        self.provider_issues = ()
        if provider is not None:
            try:
                definitions = getattr(provider, 'diagnostic_definitions', None)
                if callable(definitions):
                    self.namespace = type(provider).__module__.split('.')[0]
                    self.provider_issues = self.catalog.register_provider(self.namespace, definitions())
            except Exception:
                self.provider_issues = ('invalid_provider_metadata',)

    def create(self, code, *, context, facts=None, cause=None, namespace='os'):
        definition = self.catalog.definition(namespace, code)
        facts = {} if facts is None else facts
        if definition is None:
            definition = DiagnosticDefinition(namespace, str(code), namespace, (context.operation,),
                EvidenceBasis.DEVICE_RECEIPT if namespace != 'os' else EvidenceBasis.DECLARED_STATE, ())
            issues = ('unknown_definition',)
        else:
            issues = self.catalog.validate_usage(definition, context, facts)
        snapshot = () if issues else tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in facts.items())
        return Diagnostic(definition, context, snapshot, type(cause).__name__ if cause else None,
                          self.provider_issues + issues)

    def error(self, code, *, context, facts=None, cause=None):
        diagnostic = self.create(code, context=context, facts=facts, cause=cause)
        return DiagnosticError(diagnostic, self.safe_document(diagnostic))

    def from_exception(self, error, *, context, fallback):
        if isinstance(error, DiagnosticError):
            return error.diagnostic
        return self.create(fallback, context=context, cause=error)

    def from_driver(self, fault, *, operation):
        native = fault['native_details']
        facts = native.get('diagnostic_facts', {})
        phase = Phase.PREPARE if operation is OperationKind.DEVICE_PREPARE else Phase.EXECUTE
        if operation is OperationKind.DEVICE_EXECUTE and native.get('diagnostic_phase') == Phase.ANALYZE:
            phase = Phase.ANALYZE
        context = DiagnosticContext(operation, phase, ExecutionState(fault['execution_state']), fault['operation_id'])
        return self.create(native.get('code', fault['code']), namespace=self.namespace,
                           context=context, facts=facts)

    def enrich(self, faults, operation):
        if self.namespace is None:
            return ()
        issues = list(self.provider_issues)
        for fault in faults:
            try:
                diagnostic = self.from_driver(fault, operation=operation)
                fault['native_details']['diagnostic'] = self.to_document(diagnostic)
                issues.extend(diagnostic.reporting_issues)
            except Exception:
                issues.append('diagnostic_conversion_failed')
        return tuple(dict.fromkeys(issues))

    def safe_document(self, diagnostic):
        try:
            return self.to_document(diagnostic)
        except Exception:
            return {'schema': 'culsma_diagnostic_v1', 'code': diagnostic.definition.code,
                    'namespace': diagnostic.definition.namespace,
                    'reporting_issues': ['diagnostic_conversion_failed']}

    @staticmethod
    def to_document(diagnostic):
        definition = asdict(diagnostic.definition)
        definition['fields'] = dict(definition['fields'])
        return json.loads(json.dumps(dict(schema='culsma_diagnostic_v1', **definition,
            context=asdict(diagnostic.context), facts=dict(diagnostic.facts),
            cause_type=diagnostic.cause_type, reporting_issues=diagnostic.reporting_issues)))
