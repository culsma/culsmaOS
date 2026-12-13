"""Definitions are scoped to one host or loaded provider, never global plugin state."""
from math import isfinite

from .definitions.workspace import WorkspaceDefinitions
from .models import DiagnosticDefinition, EvidenceBasis, OperationKind, Recovery


class DiagnosticCatalog:
    def __init__(self):
        self.entries = {}
        self.register('os', WorkspaceDefinitions.entries())

    def register(self, namespace, definitions):
        pending = {}
        for definition in definitions:
            key = namespace, definition.code
            if (not namespace or definition.namespace != namespace or not definition.code
                    or not definition.owner or type(definition.revision) is not int or definition.revision < 1
                    or not definition.operations or not isinstance(definition.basis, EvidenceBasis)
                    or not all(isinstance(op, OperationKind) for op in definition.operations)
                    or not all(isinstance(item, Recovery) for item in definition.recovery)
                    or len(dict(definition.fields)) != len(definition.fields)
                    or any(kind not in ('str', 'int', 'bool', 'positions', 'number', 'optional_int') for _, kind in definition.fields)):
                return ('invalid_definition',)
            if key in pending or key in self.entries:
                return ('duplicate_definition',)
            pending[key] = definition
        self.entries.update(pending)
        return ()

    def definition(self, namespace, code):
        return self.entries.get((namespace, code))

    def register_provider(self, namespace, document):
        if namespace == 'os' or document['schema'] != 'culsma_diagnostic_definitions_v1':
            return ('unsupported_provider',)
        # The loaded provider owns the namespace. Never accept a namespace override.
        if document['namespace'] != namespace:
            return ('namespace_mismatch',)
        return self.register(namespace, (
            DiagnosticDefinition(namespace, code, namespace,
                tuple(OperationKind(op) for op in row['operations']), EvidenceBasis(row['basis']),
                tuple(Recovery(item) for item in row['recovery']), tuple(row['fields'].items()), row['revision'])
            for code, row in document['definitions'].items()))

    @staticmethod
    def validate_usage(definition, context, facts):
        issues = []
        if context.operation not in definition.operations:
            issues.append('operation_mismatch')
        fields = dict(definition.fields)
        required = {key for key, kind in definition.fields if not kind.startswith('optional_')}
        if not required <= set(facts) <= set(fields):
            issues.append('fields_mismatch')
        for field, kind in definition.fields:
            value = facts.get(field)
            if kind == 'positions':
                valid = isinstance(value, (tuple, list)) and all(isinstance(v, str) for v in value)
            elif kind == 'number':
                valid = type(value) in (int, float) and isfinite(value)
            elif kind == 'optional_int':
                valid = field not in facts or type(value) is int
            else:
                valid = type(value) is {'str': str, 'int': int, 'bool': bool}[kind]
            if not valid:
                issues.append('invalid_' + field)
        return tuple(issues)
