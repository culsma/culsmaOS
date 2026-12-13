from dataclasses import replace
from types import SimpleNamespace
import json

import pytest

from culsma_os.diagnostics.catalog import DiagnosticCatalog
from culsma_os.diagnostics.definitions.workspace import WorkspaceCode, WorkspaceDefinitions
from culsma_os.diagnostics.models import DiagnosticContext, DiagnosticError, OperationKind
from culsma_os.diagnostics.reporting import DiagnosticReporter
from culsma_os.driver_framework.interactors import NormalizedReceiptInteractor
from culsma_os.workspace_manager.state.update import InstalledRackPositions


def test_catalog_is_complete_atomic_and_checks_operation_and_schema():
    catalog = DiagnosticCatalog()
    definitions = WorkspaceDefinitions.entries()
    assert {d.code for d in definitions} == set(WorkspaceCode)
    assert len(definitions) == len(WorkspaceCode)
    first = replace(definitions[0], namespace='driver')
    assert catalog.register('driver', [first, first]) == ('duplicate_definition',)
    assert catalog.definition('driver', first.code) is None
    assert catalog.register('driver', [replace(first, revision=0)]) == ('invalid_definition',)
    assert catalog.register('driver', [first]) == ()
    assert catalog.register_provider('os', {}) == ('unsupported_provider',)
    assert catalog.register_provider('driver', dict(schema='culsma_diagnostic_definitions_v1',
                                                   namespace='os')) == ('namespace_mismatch',)
    target = catalog.definition('os', WorkspaceCode.TIP_POSITIONS_UNAVAILABLE)
    issues = catalog.validate_usage(target, DiagnosticContext.workspace({'action':'read'}), {})
    assert {'operation_mismatch', 'fields_mismatch', 'invalid_installed'} <= set(issues)


def test_installed_rack_snapshot_and_typed_failure():
    snapshot = SimpleNamespace(consumable_positions={'B3': [str(n) for n in range(1, 97)]})
    installed = InstalledRackPositions.from_snapshot(snapshot, 'B3')
    snapshot.consumable_positions['B3'].clear()
    context = DiagnosticContext.workspace(dict(action='update', request_id='box'))
    installed.validate_positions([str(n) for n in range(9, 33)], context)
    for rack, values, known in [(installed, ['97'], True),
                                (InstalledRackPositions.from_snapshot(snapshot, 'absent'), [], False)]:
        with pytest.raises(DiagnosticError) as caught:
            rack.validate_positions(values, context)
        diagnostic = caught.value.diagnostics[0]
        assert diagnostic['facts']['rack_installed'] is known
        assert diagnostic['context']['operation'] == 'state_update'
        assert diagnostic['basis'] == 'installed_geometry'
        assert diagnostic['recovery'] == ['correct_input']
        assert not diagnostic['reporting_issues']


def test_reporter_keeps_unknown_code_and_never_serializes_raw_exception():
    reporter = DiagnosticReporter()
    ctx = DiagnosticContext.workspace(dict(action='status'))
    error = reporter.error(WorkspaceCode.UPDATE_NOT_FOUND, context=ctx)
    assert reporter.from_exception(error, context=ctx, fallback='other') is error.diagnostic
    cause = ValueError('sensitive raw data')
    diagnostic = reporter.from_exception(cause, context=ctx, fallback='FUTURE_FAILURE')
    doc = reporter.to_document(diagnostic)
    assert doc['code'] == 'FUTURE_FAILURE' and doc['reporting_issues'] == ['unknown_definition']
    assert doc['cause_type'] == 'ValueError' and 'sensitive' not in json.dumps(doc)
    assert reporter.create(WorkspaceCode.UPDATE_NOT_FOUND, context=ctx).context.operation is OperationKind.STATE_READ


class LegacyMapper:
    def normalize(self, payload):
        return []

    def preparation(self, error, operation_id):
        raise ValueError('mapping failed')


class BrokenMetadata(LegacyMapper):
    def diagnostic_definitions(self):
        raise ValueError('bad metadata')


def test_broken_metadata_does_not_change_success_or_consumption():
    plan = SimpleNamespace(intent=SimpleNamespace(step_id='s'), effect_id='e',
        context=SimpleNamespace(mode='simulation', configuration_revision='r', device_id='dev'))
    payload = dict(mode='simulation', configuration_revision='r', step_id='s', outcome='completed',
                   consumed_resources={'box': 1}, payload={})
    for provider in [LegacyMapper(), BrokenMetadata()]:
        mapper = NormalizedReceiptInteractor(provider)
        receipt = mapper.map(plan, payload)
        assert receipt.outcome == 'completed' and receipt.consumed_resources == {'box': 1}
        assert bool(receipt.payload.get('reporting_issues')) == isinstance(provider, BrokenMetadata)
        assert mapper.map(plan, dict(payload, step_id='other')).outcome == 'unknown'
        original = ValueError('original cause')
        error = mapper.preparation(original, 's')
        assert error.message == str(original) and error.reporting_issues == ('preparation_fault_invalid',)


def test_real_driver_definitions_and_both_fault_paths():
    mapper_type = pytest.importorskip('culsma_driver_hamilton.interactors.fault_interactor').HamiltonFaultMappingInteractor
    from culsma_driver_hamilton.instruments.pipetting.tips.selection import TipSelector
    from culsma_os.program_manager.interactors.guidance import RunGuidanceInteractor
    mapper = NormalizedReceiptInteractor(mapper_type(), 2)
    assert not mapper.reporter.provider_issues
    method = SimpleNamespace(model='T', capacity_uL=100, supports=lambda volume: True)
    for methods, recovery in [([method], 'update_stock'), ([], 'correct_input')]:
        with pytest.raises(ValueError) as original:
            TipSelector().select([], set(), 10, methods=methods)
        error = mapper.preparation(original.value, 's')
        assert not error.reporting_issues
        doc = error.diagnostics[0]
        assert doc['recovery'][0] == recovery and doc['context']['phase'] == 'prepare'
        assert doc['facts'] == original.value.diagnostics[0]['facts']
        assert RunGuidanceInteractor().describe_fault(error.faults[0])['diagnostic'] == doc
    backend = dict(agent_diagnostic='VENUS_ANALYSIS_REJECTED', analysis=dict(http_status=400, start_requests=0))
    plan = SimpleNamespace(intent=SimpleNamespace(step_id='s'), effect_id='e',
        context=SimpleNamespace(mode='simulation', configuration_revision='r', device_id='dev'))
    payload = dict(mode='simulation', configuration_revision='r', step_id='s', outcome='rejected',
                   consumed_resources={}, payload=dict(backend=backend))
    receipt = mapper.map(plan, payload)
    fault = receipt.payload['faults'][0]
    doc = fault['native_details']['diagnostic']
    assert doc['context']['phase'] == 'analyze' and doc['context']['execution_state'] == 'not_started'
    assert doc['facts'] == backend['analysis'] and not doc['reporting_issues']
    assert fault['reason'] == 'culsma.method.analysis_rejected'
    assert receipt.outcome == 'rejected'
    backend['analysis'] = {'bad': 'data'}
    broken = mapper.map(plan, payload)
    assert broken.outcome == 'rejected' and 'fields_mismatch' in broken.payload['reporting_issues']
    assert doc['facts']['http_status'] == 400


def test_bad_renderer_keeps_original_workspace_rejection(monkeypatch):
    reporter = DiagnosticReporter()
    def fail(_):
        raise RuntimeError('renderer failed')
    monkeypatch.setattr(reporter, 'to_document', fail)
    context = DiagnosticContext.workspace({'action': 'update'})
    diagnostic = reporter.create(WorkspaceCode.UPDATE_INVALID, context=context)
    assert reporter.safe_document(diagnostic)['code'] == WorkspaceCode.UPDATE_INVALID
    rejected = reporter.error(WorkspaceCode.UPDATE_INVALID, context=context)
    assert str(rejected) == 'WORKSPACE_UPDATE_INVALID'
    assert rejected.diagnostics[0]['reporting_issues'] == ['diagnostic_conversion_failed']


def test_unknown_driver_code_and_conflicting_evidence_remain_distinct():
    mapper_type = pytest.importorskip('culsma_driver_hamilton.interactors.fault_interactor').HamiltonFaultMappingInteractor
    mapper = NormalizedReceiptInteractor(mapper_type(), 2)
    raw = mapper.fault_mapper.fault('FUTURE_CODE', 's', 'unknown')
    reporter = mapper.reporter
    diagnostic = reporter.from_driver(raw, operation=OperationKind.DEVICE_EXECUTE)
    assert diagnostic.definition.code == 'FUTURE_CODE'
    assert reporter.enrich([raw], OperationKind.DEVICE_EXECUTE) == ('unknown_definition',)
    assert raw['native_details']['code'] == 'FUTURE_CODE'
    assert raw['native_details']['diagnostic']['recovery'] == []
    raw['native_details']['diagnostic_facts'] = object()
    raw['native_details']['code'] = 'HAM_TIPS_EXHAUSTED'
    assert 'diagnostic_conversion_failed' in reporter.enrich([raw], OperationKind.DEVICE_PREPARE)
