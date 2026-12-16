"""Both drivers expose a single system layout without invoking vendor hardware."""
import json
import pytest

from culsma_os.system.layout.models import WorkspaceAddress
from tests.support.integration.hamilton import fixture, HamiltonOperationTestBackend
from tests.support.integration.hamilton_setup import SetupFixture
from tests.support.transfer_engine.plate96 import PlateFixture


def test_sparse_plate_cannot_capture_tube_allocations(fixture):
    compiled, context = fixture
    cfg = json.loads(context.config_path.read_text())
    cfg['bindings'] = {}
    cfg['layout']['carriers']['plates'] = {'model': 'CAR_HHS_3DWP', 'track': '29'}
    labware = cfg['layout']['labware']
    labware['destination_plate']['model'] = 'ABg_96_VB_DWP_2200ul'
    cfg['well_positions'] = {'destination_plate': {key: key for key in ('F4', 'F5', 'F6')}}
    context.config_path.write_text(json.dumps(cfg))
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        layout = app.system.layout
        assert layout is app.client.lifecycle.operations.space.layout
        plate = [p for p in layout.describe() if p.address.labware == 'destination_plate']
        assert [(p.address.well, p.labware_kind, p.kinds) for p in plate] == [
            (well, 'plate', ('well',)) for well in ('F4', 'F5', 'F6')]
        with pytest.raises(ValueError, match='WORKSPACE_ADDRESS_UNCONFIGURED'):
            layout.resolve(WorkspaceAddress('destination_plate', 'A1'))
        before = layout.describe()
        run, plan = SetupFixture.submit(app, compiled)
        assert plan['preflight']['status'] == 'passed'
        assert {a['labware'] for a in plan['bindings'].values()} == {'source_vessel', 'source_other'}
        assert not backend.calls
        app.client.begin_setup(run, plan['fingerprint'])
        app.client.confirm_setup(run, plan['fingerprint'], True, 'simulation_fixture')
        assert app.client.run_until_settled(run).status == 'completed'
        assert len(backend.calls) == 1
        assert before == app.system.layout.describe()
    finally:
        app.close()


def test_opentrons_supplies_typed_slot_addresses_without_enabling_automatic_setup(tmp_path):
    fixture = PlateFixture()
    _, _, app = fixture.run_case(tmp_path, fixture.source_text)
    try:
        layout = app.system.layout
        assert layout is app.client.lifecycle.operations.space.layout
        tube = layout.resolve(WorkspaceAddress('tubes', 'A1'))
        well = layout.resolve(WorkspaceAddress('plate1', 'A1'))
        assert (tube.labware_kind, tube.kinds, tube.site) == ('tube', ('tube',), '1')
        assert (well.labware_kind, well.kinds, well.site) == ('plate', ('well',), '3')
        assert well.geometry == (8, 12) and well.capacity_uL == 360
        assert not app.system.devices.configured_snapshot.setup_required
        assert not app.host.gateway.port.session.backend.protocol.commands()
    finally:
        app.close()


@pytest.mark.parametrize('mapping', [{}, {'A1':'1'}])
def test_old_numeric_binding_cannot_replace_a_missing_vessel(fixture, mapping):
    compiled, context = fixture
    cfg = json.loads(context.config_path.read_text())
    del cfg['layout']['labware']['source_other']
    del cfg['execution']['capacities_uL']['source_other']
    cfg['well_positions'] = {'destination_plate': mapping}
    context.config_path.write_text(json.dumps(cfg))
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        from culsma_os.program_manager.models import RunRequest
        app.client.start()
        run = app.client.submit_run(RunRequest(compiled.plan, compiled.state))
        assert 'SETUP_NO_FEASIBLE_LAYOUT' in app.client.get_run(run).error
        assert not backend.calls
    finally:
        app.close()


def test_manual_and_preferred_tube_locations_use_the_same_layout(fixture):
    compiled, context = fixture
    cfg = json.loads(context.config_path.read_text())
    cfg['well_positions'] = {'destination_plate': {'A1':'1'}}
    cfg.pop('bindings')
    context.config_path.write_text(json.dumps(cfg))
    before = context.config_path.read_bytes()
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run, plan = SetupFixture.submit(app, compiled)
        key = plan['items'][1]['allocation_id']
        bad = {key: {'labware':'destination_plate', 'well':'A1'}}
        with pytest.raises(ValueError, match='SETUP_NO_FEASIBLE_LOCATION'):
            app.client.revise_setup(run, {'fixed': bad})
        assert app.client.setup_plan(run)['fingerprint'] == plan['fingerprint']
        suggested = app.client.revise_setup(run, {'preferred': bad})
        assert suggested['bindings'] == plan['bindings']
        assert not suggested['items'][1]['preferred_satisfied']
        swapped = dict(zip(plan['bindings'], reversed(list(plan['bindings'].values()))))
        valid = app.client.revise_setup(run, {'fixed': swapped})
        assert valid['bindings'] == swapped
        assert not backend.calls
        app.client.begin_setup(run, valid['fingerprint'])
        app.client.confirm_setup(run, valid['fingerprint'], True, 'simulation_fixture')
        assert app.client.run_until_settled(run).status == 'completed'
        actual = {item['labware'] for item in backend.calls[0][0].report['bindings']}
        assert actual == {'source_vessel', 'source_other'}
        assert context.config_path.read_bytes() == before
    finally:
        app.close()


def test_two_programs_with_identical_declaration_ids_ignore_legacy_device_positions(fixture):
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_os.program_manager.models import RunRequest
    from tests.support.paths import ROOT
    first, context = fixture
    before = context.config_path.read_bytes()
    source = ROOT / 'examples/hamilton-pipetting-verification/02-small-transfer.culs'
    second = CompilationInteractor().compile([source])
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run, plan = SetupFixture.submit(app, first)
        other = app.client.submit_run(RunRequest(second.plan, second.state))
        assert other != run
        second_plan = app.client.setup_plan(other)
        assert plan['bindings'].keys() == second_plan['bindings'].keys()
        for loading in (plan, second_plan):
            assert [i['kind'] for i in loading['items']] == ['tube', 'tube']
            assert {i['address']['labware'] for i in loading['items']} == {'source_vessel', 'source_other'}
            assert loading['preflight']['status'] == 'passed'
        assert not backend.calls
        assert context.config_path.read_bytes() == before
    finally:
        app.close()


def test_opentrons_off_catalogue_plate_rejects_tube_before_commands(tmp_path):
    from culsma.runtime.state import init_state
    from culsma_os.bootstrap import OSApplicationFactory
    from tests.support.transfer_engine.transfer_matrix import TransferMatrixFixture

    fixture = TransferMatrixFixture()
    plan = fixture.compile(fixture.source('target << [source:50uL];'), tmp_path)

    def bind_plate(config):
        config['labware']['extra'] = {'slot':'3', 'load_name':'usascientific_96_wellplate_2.4ml_deep'}
        target = list(config['bindings'])[-1]
        config['bindings'][target] = {'labware':'extra', 'well':'A1'}

    context = fixture.context(tmp_path, plan, config_mutation=bind_plate)
    app = OSApplicationFactory().build(context)
    try:
        position = app.system.layout.resolve(WorkspaceAddress('extra', 'A1'))
        assert (position.labware_kind, position.kinds, position.capacity_uL) == ('plate', ('well',), 2400)
        result = app.execute(plan, init_state(plan))
        assert not result.ok
        assert 'WORKSPACE_CONTAINER_KIND_UNSUPPORTED' in {d.message for d in result.diagnostics}
        assert not app.host.gateway.port.session.backend.protocol.commands()
    finally:
        app.close()


def test_program_workspace_is_a_starting_plan_not_a_device_default(fixture, tmp_path):
    from dataclasses import replace
    compiled, context = fixture
    bindings = {'entry.s0::alloc': {'labware':'source_other', 'well':'1'},
                'entry.s1::alloc': {'labware':'source_vessel', 'well':'1'}}
    catalog = tmp_path / 'workspaces.json'
    catalog.write_text(json.dumps({'schema':'culsma_program_workspaces_v1', 'profiles':[
        {'id':'assigned','program':'transfer.culs','bindings':bindings,'routes':{}}]}))
    device_before = context.config_path.read_bytes()
    app = SetupFixture.app(replace(context, workspace_config_path=catalog))
    try:
        run, initial = SetupFixture.submit(app, compiled)
        assert initial['bindings'] == bindings
        assert all(item['selection'] == 'fixed' for item in initial['items'])
        revised = app.client.revise_setup(run, {})
        assert revised['bindings'] != bindings
        assert all(item['selection'] == 'automatic' for item in revised['items'])
        assert app.client.tasks.preparation.catalog.resolve(compiled.plan)['bindings'] == bindings
        assert context.config_path.read_bytes() == device_before
    finally:
        app.close()
