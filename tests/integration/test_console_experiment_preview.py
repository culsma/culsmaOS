"""Preview is an offline proposal; confirmed loading remains the dispatch gate."""
import json
from dataclasses import replace

import pytest
from tests.support.integration.shared_setup import SharedSetupHarness


def preview(shared):
    code, _, body = shared.http.request('POST', '/api/v1/programs', shared.headers,
                                       {'action':'preview', 'program_id':'transfer.culs'})
    assert code == 200, body
    return body['data']


def wait_for_plan(shared, run):
    # The worker may publish awaiting_setup before it saves the loading plan.
    shared.wait(lambda: shared.status(run)['status'] == 'awaiting_setup')

    def read_plan():
        plan = shared.client.execute({'action': 'setup-show', 'run_id': run})
        return None if plan.get('status') == 'not_generated' else plan

    return shared.wait(read_plan)


def test_preview_matches_final_loading_without_admission_or_reservation(tmp_path):
    with SharedSetupHarness(tmp_path, submit=False, programs=True) as shared:
        before = shared.context.config_path.read_bytes()
        observed = shared.client.execute({'action':'device-status'})
        view = preview(shared)
        assert view['valid'] and view['preparation']['status'] == 'available'
        assert view['preparation']['physical_observation'] is False
        estimates = view['preparation']['device_check']['supply_estimates']
        assert len(estimates) == 1 and estimates[0]['required'] == 2
        assert estimates[0]['resource_id'] == view['preparation']['plan']['supplies'][0]['id']
        assert view['preparation']['execution_options'] == {'simulation':True, 'hardware':False}
        assert not shared.client.execute({'action':'runs'})['runs']
        after = shared.client.execute({'action':'device-status'})
        assert {k:v for k,v in after.items() if k!='observed_at'} == {k:v for k,v in observed.items() if k!='observed_at'}
        assert not shared.backend.calls
        assert shared.context.config_path.read_bytes() == before
        payload = {'action':'submit', 'program_id':'transfer.culs', 'snapshot_id':view['snapshot_id'],
                   'request_id':'from-preview', 'configuration_fingerprint':view['preparation']['configuration_fingerprint']}
        code, _, response = shared.http.request('POST','/api/v1/programs',shared.headers,payload)
        assert code == 200, response
        run = response['data']['run']['run_id']
        final = wait_for_plan(shared, run)
        assert final['preflight']['supply_estimates'] == estimates
        for key in ('bindings','loadout','supplies','layout'):
            assert final[key] == view['preparation']['plan'][key]
        assert not shared.backend.calls
        assert shared.client.execute({'action':'device-status'})['resources']['station_reservations'] == []
        # A stale reviewed station must not admit a second experiment.
        payload.update(request_id='stale-preview', configuration_fingerprint='0'*64)
        assert shared.http.request('POST','/api/v1/programs',shared.headers,payload)[0] == 409
        assert len(shared.client.execute({'action':'runs'})['runs']) == 1


def test_unavailable_capacity_reports_requirements_without_creating_run(tmp_path):
    shared = SharedSetupHarness(tmp_path, submit=False, programs=True)
    config = json.loads(shared.context.config_path.read_text())
    config['execution']['capacities_uL'] = {name:1 for name in config['execution']['capacities_uL']}
    shared.context.config_path.write_text(json.dumps(config))
    with shared:
        view = preview(shared)
        assert view['preparation']['status'] == 'blocked'
        assert view['preparation']['diagnostic'] == 'SETUP_NO_FEASIBLE_LOCATION'
        assert view['preparation']['requirements'] and view['preparation']['plan'] is None
        assert not shared.client.execute({'action':'runs'})['runs'] and not shared.backend.calls


def test_preview_rejects_missing_auth_and_invalid_protocol_stays_unsubmitted(tmp_path):
    with SharedSetupHarness(tmp_path, submit=False, programs=True) as shared:
        assert shared.http.request('POST','/api/v1/programs',{'Origin':shared.url,'Content-Type':'application/json'},
            {'action':'preview','program_id':'transfer.culs'})[0] == 401
        (shared.program_root/'transfer.culs').write_text('not a valid protocol')
        view = preview(shared)
        assert not view['valid'] and 'preparation' not in view
        assert not shared.backend.calls and not shared.client.execute({'action':'runs'})['runs']


@pytest.mark.parametrize('profile', ['automatic', 'assigned', 'invalid'])
def test_preview_and_final_plan_use_only_program_scoped_bindings(tmp_path, profile):
    shared = SharedSetupHarness(tmp_path, submit=False, programs=True)
    config = json.loads(shared.context.config_path.read_text())
    # A device file can reference a removed vessel from an unrelated program.
    config['bindings'] = {'entry.s0::alloc': {'labware':'removed_plate','well':'1'},
                          'entry.s1::alloc': {'labware':'source_vessel','well':'1'}}
    shared.context.config_path.write_text(json.dumps(config))
    expected = {'entry.s0::alloc': {'labware':'source_vessel','well':'1'},
                'entry.s1::alloc': {'labware':'source_other','well':'1'}}
    if profile != 'automatic':
        expected = dict(zip(expected, reversed(list(expected.values()))))
        if profile == 'invalid':
            expected['entry.s0::alloc'] = {'labware':'destination_plate', 'well':'1'}
        path = tmp_path/'programs.json'
        path.write_text(json.dumps({'schema':'culsma_program_workspaces_v1', 'profiles':[
            {'id':'assigned','program':'transfer.culs','bindings':expected,'routes':{}}]}))
        shared.context = replace(shared.context, workspace_config_path=path)
        shared.settings = replace(shared.settings, context=shared.context)
    with shared:
        view = preview(shared)
        if profile == 'invalid':
            assert view['preparation']['status'] == 'blocked'
            assert view['preparation']['diagnostic'] == 'SETUP_NO_FEASIBLE_LOCATION'
            assert not shared.backend.calls
            return
        assert view['preparation']['plan']['bindings'] == expected
        code, _, response = shared.http.request('POST','/api/v1/programs',shared.headers,
            {'action':'submit','program_id':'transfer.culs','snapshot_id':view['snapshot_id'],
             'request_id':'preserve-sites','configuration_fingerprint':view['preparation']['configuration_fingerprint']})
        assert code == 200, response
        run = response['data']['run']['run_id']
        assert wait_for_plan(shared, run)['bindings'] == expected
        assert not shared.backend.calls


def test_preview_reports_each_blocked_requirement_at_the_authored_step(tmp_path):
    shared = SharedSetupHarness(tmp_path, submit=False, programs=True)
    source = shared.program_root/'transfer.culs'
    original = source.read_text()
    source.write_text(original.replace('[alias:50uL];', '[alias:50uL] with constraint(aseptic, gentle);'))
    with shared:
        before = shared.context.config_path.read_bytes()
        view = preview(shared)
        assert view['valid'] and view['preparation']['status'] == 'blocked', view['preparation']
        check = view['preparation']['device_check']
        diagnostic, = check['diagnostics']
        assert diagnostic['code'] == 'PREFLIGHT_OPERATION_REJECTED'
        assert diagnostic['message'].startswith('TRANSFER_CONSTRAINT_UNSUPPORTED:')
        assert diagnostic['span']['line'] == 6
        assert [(i['requirement'], i['status']) for i in check['issues']] == [
            ('aseptic', 'partial'), ('gentle', 'undeclared')]
        for item, issue in zip(diagnostic['transfer_limitations'], check['issues'], strict=True):
            assert issue['node_id'] == diagnostic['node_id'] and issue['span'] == diagnostic['span']
            assert issue['code'] == 'TRANSFER_CONSTRAINT_UNSUPPORTED'
            assert issue['device_id'] == 'shared-console-test' and issue['execution_mode'] == 'simulation'
            assert item['requirement'] in issue['summary'] and item['reason'] in issue['summary']
            assert item['reason'] in diagnostic['message']
        assert 'Only partially supported' in check['issues'][0]['summary']
        assert 'sterile conditions' in check['issues'][0]['reason']
        assert 'Support not declared' in check['issues'][1]['summary']
        assert not shared.client.execute({'action':'runs'})['runs'] and not shared.backend.calls
        assert shared.context.config_path.read_bytes() == before


def test_preview_explains_missing_processing_before_admission(tmp_path):
    shared = SharedSetupHarness(tmp_path, submit=False, programs=True)
    source = shared.program_root/'transfer.culs'
    source.write_text(source.read_text() + '\nagit(sample=source,mode=vortex,duration=3s);')
    with shared:
        view = preview(shared)
        preparation = view['preparation']
        assert view['valid'] and preparation['status'] == 'blocked'
        assert preparation['plan']['bindings']
        assert not preparation['execution_options']['simulation']
        issue = preparation['device_check']['issues'][0]
        assert issue['code'] == 'INSTRUMENT_DEVICE_NOT_CONFIGURED'
        assert issue['summary'] and issue['action'] and issue['span']['line']
        assert not shared.client.execute({'action':'runs'})['runs']
        assert not shared.backend.calls


def test_physical_preview_uses_driver_snapshot_mode_without_creating_a_run(tmp_path):
    shared = SharedSetupHarness(tmp_path, submit=False, programs=True)
    config = json.loads(shared.context.config_path.read_text())
    config['mode'] = 'physical'
    shared.context.config_path.write_text(json.dumps(config))
    with shared:
        view = preview(shared)
        assert view['preparation']['status'] == 'available', view
        assert view['preparation']['execution_options'] == {'simulation': False, 'hardware': True}
        assert not shared.client.execute({'action': 'runs'})['runs']
        assert not shared.backend.calls
