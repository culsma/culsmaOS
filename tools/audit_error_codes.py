"""Inventory diagnostic literals and unstructured raises without importing product code.

This is a static review aid, not a runtime registry. Candidate references and
dynamic raises are retained explicitly so counts cannot masquerade as coverage.
"""
import argparse
import ast
import csv
import html
import json
import re
from collections import defaultdict
from pathlib import Path


class ErrorCodeAudit:
    code_pattern = re.compile(r'^([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)(?=$|[:\s])')
    risk_pattern = re.compile(r'STALE|MISMATCH|CONFLICT|CHANGED|UNSUPPORTED|UNAVAILABLE|UNMODELLED|ISOLATED|BLOCKED|LOCKED|UNRESOLVED|REQUIRES|BUSY|HISTORY|UNCONFIRMED|RECONCIL')

    def code(self, value):
        match = self.code_pattern.match(value) if isinstance(value, str) else None
        return match.group(1) if match else None

    def migrated_violations(self, path, source, enum_type, registered):
        """Check migrated code only. Legacy inventory remains an advisory report."""
        issues = []
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and self.code(node.value):
                issues.append((node.lineno, 'bare_code', self.code(node.value)))
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id == enum_type.__name__):
                member = enum_type.__members__.get(node.attr)
                if member is None or member.value not in registered:
                    issues.append((node.lineno, 'unregistered', node.attr))
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                target = node.exc.func
                public_error = (isinstance(target, ast.Attribute) and target.attr == 'error'
                                or isinstance(target, ast.Name) and target.id == 'ConfigurationError')
                if not public_error:
                    issues.append((node.lineno, 'unregistered_raise', ast.unparse(target)))
        return issues

    def python_rows(self, path, source):
        tree = ast.parse(source, filename=str(path))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        rows, unstructured = [], []
        for node in ast.walk(tree):
            if isinstance(node, ast.Raise) and node.exc is not None:
                literals = [self.code(n.value) for n in ast.walk(node.exc)
                            if isinstance(n, ast.Constant)]
                if not any(literals):
                    unstructured.append({'path': str(path), 'line': node.lineno,
                                         'expression': ast.unparse(node.exc)})
            if not isinstance(node, ast.Constant) or not (code := self.code(node.value)):
                continue
            chain, parent = [], parents.get(node)
            while parent is not None:
                chain.append(parent)
                parent = parents.get(parent)
            scope = '.'.join(n.name for n in reversed(chain)
                             if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)))
            statements = [n for n in chain if isinstance(n, ast.stmt)]
            role = 'reference'
            if any(isinstance(n, ast.Raise) for n in statements):
                role = 'raise'
            elif any(isinstance(n, ast.Dict) and any(
                    v is node and isinstance(k, ast.Constant) and k.value in ('error', 'code', 'diagnostic')
                    for k, v in zip(n.keys, n.values)) for n in chain):
                role = 'error_field'
            elif any(isinstance(n, ast.Call) and re.search(
                    r'Error|Diagnostic|ExecutionResult|mark_failed|mark_rejected|rejection|fail', ast.unparse(n.func))
                    for n in chain):
                role = 'diagnostic_call'
            rows.append({'code': code, 'path': str(path), 'line': node.lineno, 'symbol': scope,
                         'role': role, 'conditions': [ast.unparse(n.test) for n in reversed(chain) if isinstance(n, ast.If)],
                         'statement': ast.unparse(statements[0]) if statements else node.value})
        return rows, unstructured

    def text_rows(self, path, source):
        # Frontend and JSON are references unless an explicit throw is on the line.
        rows = []
        for number, line in enumerate(source.splitlines(), 1):
            for match in re.finditer(r'''["']([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)["']''', line):
                rows.append({'code': match.group(1), 'path': str(path), 'line': number,
                             'symbol': '', 'role': 'throw' if 'throw ' in line else 'reference',
                             'conditions': [], 'statement': line.strip()})
        return rows

    def scan(self, roots):
        rows, unstructured, files = [], [], []
        for root in roots:
            for directory in (root / 'src', root / 'frontend/console/lib'):
                if not directory.exists():
                    continue
                for path in sorted(directory.rglob('*')):
                    if not path.is_file() or path.suffix not in ('.py', '.dart', '.js', '.ts', '.json'):
                        continue
                    if any(part in ('__pycache__', 'node_modules', 'build') for part in path.parts):
                        continue
                    source = path.read_text(encoding='utf-8')
                    files.append(str(path))
                    if path.suffix == '.py':
                        found, dynamic = self.python_rows(path, source)
                        rows.extend(found)
                        unstructured.extend(dynamic)
                    else:
                        rows.extend(self.text_rows(path, source))
        grouped = defaultdict(list)
        for row in rows:
            grouped[row['code']].append(row)
        codes = []
        for code, uses in sorted(grouped.items()):
            codes.append({'code': code, 'review_priority': 'state_or_capability' if self.risk_pattern.search(code) else 'other',
                          'emission_observed': any(row['role'] != 'reference' for row in uses), 'occurrences': uses})
        return {'scope': [str(root) for root in roots], 'files_scanned': len(files),
                'limitations': 'Static literals include status/constant candidates. Dynamic propagation, free-text errors and native numeric codes are separate; an occurrence is not proof of a defect or runtime coverage.',
                'counts': {'literal_identities': len(codes), 'occurrences': len(rows),
                           'emission_observed': sum(c['emission_observed'] for c in codes),
                           'priority_candidates': sum(c['review_priority'] == 'state_or_capability' for c in codes),
                           'unstructured_or_dynamic_raises': len(unstructured)},
                'codes': codes, 'unstructured_raises': unstructured}

    def write(self, report, destination):
        destination.mkdir(parents=True, exist_ok=True)
        (destination / 'error-code-inventory.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        with (destination / 'error-code-inventory.tsv').open('w', newline='') as stream:
            writer = csv.writer(stream, delimiter='\t')
            writer.writerow(('code', 'priority_candidate', 'role', 'path', 'line', 'symbol', 'conditions', 'statement'))
            for code in report['codes']:
                for row in code['occurrences']:
                    writer.writerow((row['code'], code['review_priority'], row['role'], row['path'], row['line'],
                                     row['symbol'], ' && '.join(row['conditions']), row['statement']))
        (destination / 'error-code-inventory.html').write_text(self.html_report(report), encoding='utf-8')

    def html_report(self, report):
        entries = []
        for code in report['codes']:
            locations = ''.join('<li><code>' + html.escape(row['path'] + ':' + str(row['line'])) + '</code><br>'
                + html.escape(row['symbol'] + ' — ' + row['role'])
                + '<pre>' + html.escape('Conditions: ' + ' && '.join(row['conditions']) + '\n' + row['statement']) + '</pre></li>'
                for row in code['occurrences'])
            entries.append('<details><summary>' + html.escape(code['code']) + ' · '
                + ('Emission found' if code['emission_observed'] else 'Reference or constant only') + ' · '
                + ('Review state or capability first' if code['review_priority'] == 'state_or_capability' else 'Other')
                + '</summary><ul>' + locations + '</ul></details>')
        return '''<!doctype html><meta charset="utf-8"><title>OS / Hamilton error codes</title>
<style>body{font:16px system-ui;margin:32px;max-width:1400px}input{width:95%;padding:12px;position:sticky;top:0;background:white}details{padding:10px;border-bottom:1px solid #ddd}summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f5f5;padding:10px}code{overflow-wrap:anywhere}</style>
<h1>OS / Hamilton static error code inventory</h1><p>Search by code, module, method or condition. Each match needs review. This scan can miss dynamic codes, uncoded exceptions and native numeric errors. See the accompanying report for findings.</p>
<input id="search" placeholder="Search for TIP, LOCKED or manual_update"><p id="count"></p>
''' + ''.join(entries) + '''<script>const items=[...document.querySelectorAll('details')];function filter(){let n=0;const q=document.querySelector('#search').value.toLowerCase();for(const item of items){item.hidden=!item.textContent.toLowerCase().includes(q);if(!item.hidden)n++}document.querySelector('#count').textContent=n+' / '+items.length+' entries'}document.querySelector('#search').addEventListener('input',filter);filter();</script>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    audit = ErrorCodeAudit()
    report = audit.scan([root.resolve() for root in args.root])
    audit.write(report, args.output)
    print(json.dumps({'files_scanned': report['files_scanned'], **report['counts']}))


if __name__ == '__main__':
    main()
