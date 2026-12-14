"""Normal resident entry, subsequent execution and cold reopen after operator updates."""
import pytest
from culsma_os.auth.interactors import TokenInteractor
from culsma_os.auth.repository import SessionCredentialRepository
from culsma_os.console.adapters.mcp import MCPServerAdapter
from culsma_os.system.operator_requests import ConsoleWorkspaceStateInteractor
from tests.support.integration.resident_host import ResidentHarness
from tests.support.integration.resident_docking import ResidentDockingHarness
from tests.support.workspace_manager.manual_update import ManualStockFactory


@pytest.mark.integration
def test_manual_stock_update_through_mcp_is_used_by_next_run_and_restart(tmp_path):
    factory = ManualStockFactory()
    host = ResidentHarness(tmp_path, factory).start()
    try:
        tokens = TokenInteractor(SessionCredentialRepository())
        bridge = MCPServerAdapter(None, None, None,
            workspace_state=ConsoleWorkspaceStateInteractor(tokens, host.client))
        bridge.raw_credential = 'Bearer ' + tokens.issue_automation_session()
        first = host.submit(request_id='run-before')['run_id']
        host.wait(lambda: host.status(first)['status'] == 'completed')
        host.wait(lambda: not host.client.execute({'action':'device-status'})['resources']['station_reservations'])
        before = host.client.execute({'action':'device-status'})['devices'][0]['consumables']['tips']
        used = before['known_consumed']
        assert used > 0
        import asyncio
        import json
        from mcp.server.mcpserver.exceptions import ToolError
        server = bridge.make_server(bridge.raw_credential)
        with pytest.raises(ToolError) as failed:
            asyncio.run(server.call_tool('update_workspace_state',
                dict(request_id='invalid-box', resource_id='tips', available_positions=['97'])))
        prefix, document = str(failed.value).split('\n', 1)
        assert prefix.endswith('WORKSPACE_TIP_POSITIONS_UNAVAILABLE (conflict)')
        diagnostic = json.loads(document)['diagnostics'][0]
        assert diagnostic['facts']['installed'] == list(map(str, range(1, 97)))
        assert diagnostic['context']['request_id'] == 'invalid-box'
        assert diagnostic['recovery'] == ['correct_input']
        bridge.update_workspace_state('empty-box', resource_id='tips', available_positions=[])
        receipt = bridge.update_workspace_state('new-box', resource_id='tips', available_positions=['5','6','7','8'])
        assert receipt['baseline'] == used and receipt['status'] == 'applied'
        second = host.submit(request_id='run-after')['run_id']
        host.wait(lambda: host.status(second)['status'] == 'completed')
        assert factory.ports[-1].loaded == ['5','6','7','8']
        after = host.client.execute({'action':'device-status'})['devices'][0]['consumables']['tips']
        assert after['current_load_id'] == 'new-box'
        assert after['current_load_consumed'] == used
        assert after['available_from_records'] == 4 - used
        assert bridge.workspace_update_status('new-box') == receipt
    finally:
        host.stop()
    reopened = ResidentHarness(tmp_path, ManualStockFactory()).start()
    try:
        view = reopened.client.execute({'action':'workspace-state','workspace_state_request':{'action':'read'},
                                       'workspace_state_origin':'operator'})
        assert view['loads'][-1]['request_id'] == 'new-box'
        assert reopened.sessions.ports[-1].loaded == ['5','6','7','8']
        assert reopened.sessions.ports[-1].remaining == 4 - used
    finally:
        reopened.stop()


@pytest.mark.integration
def test_manual_plate_update_changes_next_official_simulator_run(tmp_path):
    host = ResidentDockingHarness(tmp_path).start()
    try:
        request = {'action':'update','request_id':'plate-moved','labware_positions':{'assay':'D2'}}
        result = host.client.execute({'action':'workspace-state','workspace_state_request':request,
                                      'workspace_state_origin':'operator'})
        assert result['status'] == 'applied' and result['positions']['assay'] == 'D2'
        assert not host.sessions.dispatches  # Declaration itself executes no device operation.
        run_id = host.submit(request_id='after-manual-move')['run_id']
        host.wait(lambda: host.status(run_id)['status'] in {'completed','failed','needs_reconciliation'})
        assert host.status(run_id)['status'] == 'completed', host.status(run_id)
        moves = [a for a in host.attempts(run_id) if a['context']['description'].get('operation_kind') == 'labware_move']
        assert moves[0]['context']['description']['motion_intent']['source'] == 'D2'
        state = host.client.execute({'action':'workspace-state','workspace_state_request':{'action':'read'},
                                     'workspace_state_origin':'operator'})
        assert state['positions']['assay'] == 'D1'
        assert len(state['position_updates']) == 1
    finally:
        host.stop()


@pytest.mark.integration
def test_console_http_update_returns_same_persisted_receipt(tmp_path):
    from culsma_os.console.models import ConsoleSettings
    from culsma_os.console.providers import ConsoleApplicationFactory
    from tests.support.console.http import ConsoleHTTPHarness
    from tests.support.console.programs import session_headers
    host = ResidentHarness(tmp_path, ManualStockFactory()).start()
    try:
        run_id = host.submit(request_id='register-device')['run_id']
        host.wait(lambda: host.status(run_id)['status'] == 'completed')
        host.wait(lambda: not host.client.execute({'action':'device-status'})['resources']['station_reservations'])
        server = ConsoleApplicationFactory().build(ConsoleSettings(host.endpoint, 0,
            drafts_path=tmp_path/'drafts.sqlite3', view_store_path=tmp_path/'views.sqlite3'))
        with ConsoleHTTPHarness(server) as console:
            headers = session_headers(console)
            payload = {'action':'update','request_id':'http-empty','resource_id':'tips','available_positions':[]}
            code, _, failure = console.request('POST','/api/v1/workspace/state',headers,
                dict(payload, available_positions=['99']))
            assert code == 409
            diagnostic = failure['error']['diagnostics'][0]
            assert diagnostic['code'] == failure['error']['code'] == 'WORKSPACE_TIP_POSITIONS_UNAVAILABLE'
            assert diagnostic['facts']['requested'] == ['99'] and diagnostic['facts']['rack_installed']
            code, _, body = console.request('POST','/api/v1/workspace/state',headers,payload)
            assert code == 200, body
            assert body['data']['status'] == 'applied'
            code, _, status = console.request('POST','/api/v1/workspace/state',headers,
                                               {'action':'status','request_id':'http-empty'})
            assert code == 200 and status == body
            assert len(host.sessions.ports[0].executions) > 0
    finally:
        host.stop()


@pytest.mark.integration
def test_restart_after_driver_completion_does_not_replay_old_manual_position(tmp_path, monkeypatch):
    from culsma.runtime.state import init_state
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.program_manager.models import RunRequest
    from tests.support.workspace_manager.labware_motion import MotionFixture
    plan, context, app = MotionFixture().build(tmp_path)
    try:
        app.client.start()
        motion = app.system.state.positions
        revision, positions = motion.positions()
        motion.repository.update_manual(motion.snapshot.device_id, motion.snapshot.configuration_revision,
            positions, revision, positions, {'request_id':'initial-placement','revision':revision+1,
                'device_id':motion.snapshot.device_id,'positions':positions,'before':positions})
        def interrupt_after_completion(*args):
            raise KeyboardInterrupt('driver completed; host position receipt not registered')
        monkeypatch.setattr(motion, 'register', interrupt_after_completion)
        run_id = app.client.submit_run(RunRequest(plan, init_state(plan)))
        with pytest.raises(KeyboardInterrupt):
            app.client.run_until_settled(run_id)
        assert motion.positions()[0] == 1
        assert app.host.gateway.port.session.motion.state['revision'] == 2
        assert app.host.gateway.port.session.motion.positions()['assay'] == 'D2'
    finally:
        app.close()
    reopened = OSApplicationFactory().build(context)
    try:
        reopened.client.start()
        session = reopened.host.gateway.port.session
        assert session.motion.state['revision'] == 2
        assert str(session.backend.labware['assay'].parent) == 'D2'
        assert not session.backend.protocol.commands()
        reopened.client.take_over_run(run_id)
        assert reopened.client.lifecycle.operations.motions.motion.positions()[0] == 2
        reopened.client.run_until_settled(run_id)
        assert reopened.client.get_run(run_id).status == 'completed'
        assert session.motion.positions()['assay'] == 'D1'
        assert session.motion.state['revision'] == 3
    finally:
        reopened.close()


def test_simulated_positions_and_update_receipts_belong_to_one_station(tmp_path):
    """Same driver, device ID, simulator and station root, different station identities."""
    from dataclasses import replace

    observations = []
    for station in ('B', 'A', 'B', 'A'):
        directory = tmp_path / station
        directory.mkdir(exist_ok=True)
        host = ResidentDockingHarness(directory)
        host.context = replace(host.context, station_id=station, station_root=tmp_path / 'stations')
        host.settings = replace(host.settings, context=host.context)
        host.start()
        try:
            command = {'action': 'workspace-state', 'workspace_state_origin': 'operator'}
            if station == 'A' and len(observations) == 1:
                result = host.client.execute({**command, 'workspace_state_request': {
                    'action': 'update', 'request_id': 'move-in-A', 'labware_positions': {'assay': 'D2'}}})
                assert result['status'] == 'applied'
            current = host.client.execute({**command, 'workspace_state_request': {'action': 'read'}})
            device = host.client.execute({'action': 'device-status'})['devices'][0]
            assert current['positions'] == device['positions']['current']
            observations.append((station, current['positions']['assay'],
                                 [row['request_id'] for row in current['position_updates']]))
            assert not host.sessions.dispatches
        finally:
            host.stop()
    assert observations == [('B', 'D1', []), ('A', 'D2', ['move-in-A']),
                            ('B', 'D1', []), ('A', 'D2', ['move-in-A'])]
