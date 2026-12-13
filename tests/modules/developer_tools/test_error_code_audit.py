from pathlib import Path
from tools.audit_error_codes import ErrorCodeAudit


def test_python_audit_preserves_owner_condition_and_dynamic_raise():
    rows, dynamic = ErrorCodeAudit().python_rows(Path('sample.py'), '''
class Stock:
    def update(self, current):
        if current == 'old':
            raise ValueError('STOCK_STALE: replace current declaration')
        raise ValueError(current)
''')
    assert len(rows) == 1
    assert rows[0]['code'] == 'STOCK_STALE'
    assert rows[0]['symbol'] == 'Stock.update'
    assert rows[0]['conditions'] == ["current == 'old'"]
    assert rows[0]['role'] == 'raise'
    assert dynamic == [{'path': 'sample.py', 'line': 6, 'expression': 'ValueError(current)'}]


def test_scan_retains_reference_only_candidates_and_exports(tmp_path):
    source = tmp_path / 'src'
    source.mkdir()
    (source / 'a.py').write_text("mode = 'PHYSICAL_MODE'\nresult = {'error': 'STOCK_BUSY'}\n")
    frontend = tmp_path / 'frontend/console/lib'
    frontend.mkdir(parents=True)
    (frontend / 'a.dart').write_text("throw StateError('STOCK_BUSY');\n")
    audit = ErrorCodeAudit()
    report = audit.scan([tmp_path])
    assert report['files_scanned'] == 2
    assert report['counts']['literal_identities'] == 2
    assert report['counts']['emission_observed'] == 1
    assert report['codes'][0]['emission_observed'] is False
    assert [r['role'] for r in report['codes'][1]['occurrences']] == ['error_field', 'throw']
    audit.write(report, tmp_path / 'report')
    assert (tmp_path / 'report/error-code-inventory.tsv').read_text().count('STOCK_BUSY') == 4


def test_migrated_workspace_errors_require_registered_declarations():
    from culsma_os.diagnostics.definitions.workspace import WorkspaceCode, WorkspaceDefinitions
    from tests.support.paths import ROOT
    audit = ErrorCodeAudit()
    registered = {d.code for d in WorkspaceDefinitions.entries()}
    for name in ('state/update.py', 'operator_requests.py'):
        path = ROOT / 'src/culsma_os/workspace_manager' / name
        assert not audit.migrated_violations(path, path.read_text(), WorkspaceCode, registered)
    bad = "raise ValueError('NEW_LOCK')\ncode = WorkspaceCode.UNKNOWN"
    assert {issue[1] for issue in audit.migrated_violations('bad.py', bad, WorkspaceCode, registered)} == {
        'bare_code', 'unregistered', 'unregistered_raise'}
