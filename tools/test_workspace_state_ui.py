"""Flutter's actual API client through HTTP and resident to the station ledger.

Uses an isolated fake device, then verifies a subsequent run restores the saved stock.
No external station, remote install or physical command is involved.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from culsma_os.console.models import ConsoleSettings
from culsma_os.console.providers import ConsoleApplicationFactory
from tests.support.console.http import ConsoleHTTPHarness
from tests.support.integration.resident_host import ResidentHarness
from tests.support.workspace_manager.manual_update import ManualStockFactory


def run():
    output = ROOT / 'run-artifacts/workspace-state-ui-20261209'
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='workspace-ui-') as directory, patch.dict(os.environ):
        root = Path(directory)
        os.environ['CULSMA_OS_STATION_ROOT'] = str(root/'station')
        os.environ['CULSMA_OS_STATION_ID'] = 'workspace-ui-fixture'
        factory = ManualStockFactory()
        host = ResidentHarness(root, factory).start()
        try:
            first = host.submit(request_id='before-ui')['run_id']
            host.wait(lambda: host.status(first)['status'] == 'completed')
            host.wait(lambda: not host.client.execute({'action':'device-status'})['resources']['station_reservations'])
            server = ConsoleApplicationFactory().build(ConsoleSettings(host.endpoint, 0,
                drafts_path=root/'drafts.sqlite3', view_store_path=root/'views.sqlite3'))
            with ConsoleHTTPHarness(server):
                tokens = server.sessions.tokens
                tokens.token = None
                with patch('culsma_os.auth.interactors.secrets.token_urlsafe', return_value='workspace-ui-fixture-only'):
                    tokens.issue_console_session()
                flutter = os.environ.get('CULSMA_OS_FLUTTER', 'fvm')
                command = [flutter] if Path(flutter).name == 'flutter' else [flutter, 'flutter']
                with (output/'http-ui.log').open('w') as log:
                    result = subprocess.run(command + ['test', '--no-pub', '--reporter', 'expanded',
                        'test/console/workspace_http_test.dart',
                        '--dart-define=WORKSPACE_UI_ORIGIN=http://127.0.0.1:' + str(server.server_port)],
                        cwd=ROOT/'frontend/console', stdout=log, stderr=subprocess.STDOUT, timeout=120)
                assert result.returncode == 0, (output/'http-ui.log').read_text()
            second = host.submit(request_id='after-ui')['run_id']
            host.wait(lambda: host.status(second)['status'] in {'completed','failed','needs_reconciliation'})
            assert host.status(second)['status'] == 'completed'
            assert factory.ports[-1].loaded == ['5','6','7','8']
            view = host.client.execute({'action':'workspace-state','workspace_state_request':{'action':'read'},
                                       'workspace_state_origin':'test'})
            assert len(view['loads']) == 2
            assert view['supplies']['tips']['used_count'] > 0
            print('Passed: Flutter API -> HTTP -> resident -> durable empty/refill updates -> next run restoration.')
        finally:
            host.stop()


if __name__ == '__main__':
    run()
