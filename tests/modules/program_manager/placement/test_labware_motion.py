from tests.support.paths import ROOT
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import ast
import json
import pytest
from culsma.driver.stub import StubDriver
from culsma.runtime.executor import run
from culsma.runtime.state import init_state
from culsma.runtime.material.args import arg_string
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.program_manager.models import RunRequest
from tests.support.transfer_engine.transfer_matrix import TransferMatrixFixture, BUFFER
from tests.support.workspace_manager.labware_motion import SOURCE, MotionFixture


@pytest.mark.integration
@pytest.mark.parametrize("pipette", ["flex_1channel_1000", "flex_1channel_50"])
def test_move_transfer_return_matches_language(tmp_path, monkeypatch, pipette):
    def change(raw):
        raw["pipette"] = pipette
        raw["tiprack"]["load_name"] = "opentrons_flex_96_tiprack_50ul" if pipette.endswith("50") else "opentrons_flex_96_tiprack_1000ul"
    plan, context, app = MotionFixture().build(tmp_path, change)
    session = app.host.gateway.port.session
    locations = []
    original = session.backend.pipette.aspirate
    def observe(*args, **kwargs):
        locations.append(str(session.backend.labware["assay"].parent))
        return original(*args, **kwargs)
    monkeypatch.setattr(session.backend.pipette, "aspirate", observe)
    try:
        result = app.execute(plan, init_state(plan))
        assert result.ok, [d.to_dict() for d in result.diagnostics]
        baseline = run(plan, StubDriver(), init_state(plan))
        assert result.state.artifacts["material_state"] == baseline.state.artifacts["material_state"]
        assert result.state.artifacts["protocol_outputs"] == baseline.state.artifacts["protocol_outputs"]
        assert locations == ["D2", "D1"]
        assert len(session.motion.receipts) == 2 and len(session.backend.receipts) == 2
        assert [c for c in session.backend.protocol.commands() if "with gripper" in c] == [
            "Moving nest_96_wellplate_200ul_flat to slot D2 with gripper",
            "Moving nest_96_wellplate_200ul_flat to slot D1 with gripper"]
        motions = app.client.lifecycle.operations.motions
        revision, positions = motions.motion.positions()
        assert revision == 2 and positions["assay"] == "D1"
        identity = result.user_result["os"]["run_id"]
        assert app.host.material.get(identity)[2] == 2
        attempts = app.client.lifecycle.evidence.attempts_for_run(identity)
        assert len(attempts) == 4
        assert all(motions.registered(a, app.client.lifecycle.evidence.find_evidence(a.effect_id))
            for a in attempts if motions.is_move_attempt(a))
        assert not app.client.lifecycle.operations.resource.occupied()
    finally:
        app.close()


@pytest.mark.integration
@pytest.mark.parametrize("problem", ["occupied", "unknown-step", "untyped-carrier"])
def test_route_rejections_have_no_actions(tmp_path, problem):
    def change(raw):
        first = next(iter(raw["labware_moves"]))
        if problem == "occupied": raw["labware_moves"][first][0]["destination"] = "D3"
        if problem == "unknown-step": raw["labware_moves"]["missing"] = raw["labware_moves"].pop(first)
        if problem == "untyped-carrier":
            raw["labware"]["stock"] = {"load_name":"nest_96_wellplate_200ul_flat", "slot":"C1"}
            raw["labware_moves"][first][0]["labware"] = "stock"
    plan, _, app = MotionFixture().build(tmp_path, change, source=SOURCE.replace("capacity=2000uL", "capacity=200uL") if problem == "untyped-carrier" else SOURCE)
    try:
        result = app.execute(plan, init_state(plan))
        expected = "WORKSPACE_CONTAINER_KIND_UNSUPPORTED" if problem == "untyped-carrier" else "MOTION_"
        assert not result.ok and expected in str(result.diagnostics)
        assert result.user_result["os"]["preflight"]["status"] == "rejected"
        assert not app.host.gateway.port.session.backend.protocol.commands()
        assert not app.client.lifecycle.evidence.attempts_for_run(result.user_result["os"]["run_id"])
    finally:
        app.close()


@pytest.mark.integration
def test_unknown_move_blocks_transfer_and_restart(tmp_path, monkeypatch):
    plan, context, app = MotionFixture().build(tmp_path)
    identity, pending = MotionFixture().waiting(app, plan)
    session = app.host.gateway.port.session
    original = session.backend.protocol.move_labware
    def uncertain(*args, **kwargs):
        original(*args, **kwargs)
        raise TimeoutError("lost completion after virtual move")
    monkeypatch.setattr(session.backend.protocol, "move_labware", uncertain)
    try:
        result = app.client.run_until_settled(identity)
        assert result.status == "needs_reconciliation"
        assert not session.backend.receipts
        assert app.client.lifecycle.operations.resource.occupied()
        assert app.client.lifecycle.operations.motions.motion.positions()[0] == 0
        assert app.client.lifecycle.operations.resource.reservations.get(identity).status == "active"
    finally:
        app.close()
    restarted = OSApplicationFactory().build(context)
    try:
        restarted.client.take_over_run(identity)
        restarted.client.start()
        assert restarted.client.run_until_settled(identity).status == "needs_reconciliation"
        assert not restarted.host.gateway.port.session.backend.protocol.commands()
        assert restarted.client.lifecycle.operations.resource.occupied()
    finally:
        restarted.close()


@pytest.mark.integration
@pytest.mark.parametrize("point", ["registration", "after-registration"])
def test_saved_evidence_repairs_position_without_replay(tmp_path, monkeypatch, point):
    plan, context, app = MotionFixture().build(tmp_path)
    identity, pending = MotionFixture().waiting(app, plan)
    motion = app.system.state.positions
    original = motion.register
    def crash(*args, **kwargs):
        if point == "after-registration": original(*args, **kwargs)
        raise KeyboardInterrupt("after durable motion completion")
    monkeypatch.setattr(motion, "register", crash)
    try:
        with pytest.raises(KeyboardInterrupt): app.client.lifecycle.operations.dispatch_ready(identity)
        assert len(app.host.gateway.port.session.motion.receipts) == 1
        assert not app.host.gateway.port.session.backend.receipts
        assert app.client.lifecycle.evidence.find_evidence(pending.effect_id + "/motion/0").outcome == "completed"
    finally:
        app.close()
    restarted = OSApplicationFactory().build(context)
    try:
        assert str(restarted.host.gateway.port.session.backend.labware["assay"].parent) == "D2"
        restarted.client.take_over_run(identity)
        restarted.client.start()
        record = restarted.client.run_until_settled(identity)
        assert record.status == "completed", record
        session = restarted.host.gateway.port.session
        assert len(session.motion.receipts) == 1  # Only the new, later return move.
        assert session.motion.receipts[0].payload["request"]["source"] == "D2"
        assert len(session.backend.receipts) == 2
        assert restarted.host.result(identity).state.artifacts["material_state"] == run(plan, StubDriver()).state.artifacts["material_state"]
    finally:
        restarted.close()


@pytest.mark.integration
def test_position_registration_does_not_change_material(tmp_path):
    plan, _, app = MotionFixture().build(tmp_path)
    try:
        identity, pending = MotionFixture().waiting(app, plan)
        before = deepcopy(pending.before_material_state)
        motions = app.client.lifecycle.operations.motions
        assert motions.before_effect(identity, pending)
        assert app.client.execution.get_pending_action(identity).before_material_state == before
        with pytest.raises(KeyError): app.host.material.get(identity)
        assert motions.motion.positions()[0] == 1
        app.client.run_until_settled(identity)
    finally:
        app.close()


def test_motion_architecture():
    root = ROOT/"src/culsma_os"
    for filename in ("program_manager/placement/movement_planning.py", "scheduler/interactors.py"):
        imports = [n.module or "" for n in ast.walk(ast.parse((root/filename).read_text())) if isinstance(n, ast.ImportFrom)]
        assert not any(n.startswith(("culsma_opentrons", "opentrons")) for n in imports)
    assert "class CarrierRef" in (root/"system/layout/models.py").read_text()
    source = (root/"scheduler/interactors.py").read_text()
    motion = next(node for node in ast.parse(source).body
                  if isinstance(node, ast.ClassDef) and node.name == "MotionSchedulerInteractor")
    assert "material.reconcile" not in ast.get_source_segment(source, motion)


@pytest.mark.integration
@pytest.mark.parametrize("interrupt", [False, True])
def test_refused_move_fails_only_the_pending_request(tmp_path, monkeypatch, interrupt):
    from culsma_os.driver_framework.models import DeviceReceipt
    plan, context, app = MotionFixture().build(tmp_path)
    identity, pending = MotionFixture().waiting(app, plan)

    def refuse(plan, permit, attempt_id):
        assert plan.description["operation_kind"] == "labware_move"
        return DeviceReceipt("rejected", plan.context.mode, plan.intent.step_id,
                             plan.context.configuration_revision, {}, {})

    def crash(*args, **kwargs):
        raise KeyboardInterrupt("saved move refusal")

    monkeypatch.setattr(app.host.gateway, "execute", refuse)
    try:
        if interrupt:
            monkeypatch.setattr(app.client.lifecycle.operations.state, "register_rejection", crash)
            with pytest.raises(KeyboardInterrupt):
                app.client.run_until_settled(identity)
            app.close()
            app = OSApplicationFactory().build(context)
            app.client.take_over_run(identity)
            app.client.start()
        record = app.client.run_until_settled(identity)
        assert record.status == "failed" and record.error == "MOTION_DEVICE_REJECTED"
        result = app.client.execution.get_result(identity)
        assert result.settled and result.state.step_status[pending.step_id] == "failed"
        assert app.client.lifecycle.operations.motions.motion.positions()[0] == 0
        assert not app.host.gateway.port.session.backend.receipts
    finally:
        app.close()


@pytest.mark.integration
@pytest.mark.parametrize("problem", ["missing-receipt", "malformed-completion"])
def test_unconfirmed_motion_never_commits_position(tmp_path, monkeypatch, problem):
    plan, context, app = MotionFixture().build(tmp_path)
    identity, pending = MotionFixture().waiting(app, plan)
    operations = app.client.lifecycle.operations
    original = app.host.gateway.execute
    def altered(plan, permit, attempt_id):
        receipt = original(plan, permit, attempt_id)
        if plan.description.get("operation_kind") == "labware_move":
            if problem == "missing-receipt": raise TimeoutError("receipt lost")
            payload = deepcopy(receipt.payload)
            payload["request"]["destination"] = "C2"
            return replace(receipt, payload=payload)
        return receipt
    monkeypatch.setattr(app.host.gateway, "execute", altered)
    try:
        assert app.client.run_until_settled(identity).status == "needs_reconciliation"
        assert operations.motions.motion.positions()[0] == 0
        occupied = operations.resource.occupied()
        assert any("slot:D1" in value for value in occupied)
        assert any("slot:D2" in value for value in occupied)
        assert not app.host.gateway.port.session.backend.receipts
    finally:
        app.close()
    restarted = OSApplicationFactory().build(context)
    try:
        restarted.client.take_over_run(identity)
        restarted.client.start()
        assert restarted.client.run_until_settled(identity).status == "needs_reconciliation"
        assert not restarted.host.gateway.port.session.backend.protocol.commands()
    finally:
        restarted.close()


@pytest.mark.integration
def test_cancel_repairs_completed_motion_without_pipetting(tmp_path, monkeypatch):
    plan, context, app = MotionFixture().build(tmp_path)
    identity, pending = MotionFixture().waiting(app, plan)
    def crash(*args, **kwargs): raise KeyboardInterrupt("before position registration")
    monkeypatch.setattr(app.system.state.positions, "register", crash)
    try:
        with pytest.raises(KeyboardInterrupt): app.client.lifecycle.operations.dispatch_ready(identity)
        app.client.lifecycle.tasks.request_cancel(identity)
    finally:
        app.close()
    restarted = OSApplicationFactory().build(context)
    try:
        restarted.client.take_over_run(identity)
        assert restarted.client.get_run(identity).status == "cancelled"
        assert restarted.client.lifecycle.operations.motions.motion.positions()[1]["assay"] == "D2"
        assert not restarted.host.gateway.port.session.backend.protocol.commands()
        assert not restarted.client.lifecycle.operations.resource.occupied()
    finally:
        restarted.close()


@pytest.mark.integration
def test_repeated_runs_keep_position_history_and_do_not_double_register(tmp_path):
    plan, context, app = MotionFixture().build(tmp_path)
    try:
        for expected in (2, 4):
            result = app.execute(plan, init_state(plan))
            assert result.ok
            motion = app.system.state.positions
            assert motion.positions()[0] == expected
            identity = result.user_result["os"]["run_id"]
            for attempt in app.client.lifecycle.evidence.attempts_for_run(identity):
                if app.client.lifecycle.operations.motions.is_move_attempt(attempt):
                    motion.register(attempt, app.client.lifecycle.evidence.find_evidence(attempt.effect_id))
            assert motion.positions()[0] == expected
        assert len(app.host.gateway.port.session.motion.receipts) == 4
        assert len(app.host.gateway.port.session.backend.receipts) == 4
    finally:
        app.close()



def test_preview_projects_a_move_without_opening_station_tables_or_mutating_positions():
    import sqlite3
    from types import SimpleNamespace
    from culsma_os.program_manager.placement.preview import WorkspacePreview

    snapshot = SimpleNamespace(labware_geometries={}, motion_capabilities={
        'movable_labware': ['plate'], 'destinations': ['source', 'receiver']})
    initial = {'plate': 'source'}
    with sqlite3.connect(':memory:') as connection:
        _, planner = WorkspacePreview.build(connection, snapshot, {'locations': []},
                                             {'bindings': {}}, initial)
        projected = planner.placement.project_move('plate', 'source', 'receiver', planner.positions())
        assert projected == (1, {'plate': 'receiver'})
        assert initial == {'plate': 'source'}
        initial.clear()
        assert planner.positions() == (0, {'plate': 'source'})
        assert not hasattr(planner, 'register') and not hasattr(planner, 'repository')
        assert not connection.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('os_labware_positions', 'os_station_motion_intents')"
        ).fetchall()


@pytest.mark.integration
@pytest.mark.parametrize('destinations', [[], ['D2'], ['D2', 'D1']])
def test_dispatch_follows_program_route_instead_of_default_count(tmp_path, destinations):
    plan, context = MotionFixture().prepare(tmp_path)
    deck = json.loads((tmp_path / 'deck.json').read_text())
    first = next(iter(deck['labware_moves']))
    routes = {first: [{'labware': 'assay', 'destination': target} for target in destinations]} if destinations else {}
    catalog = tmp_path / 'workspaces.json'
    catalog.write_text(json.dumps({'schema': 'culsma_program_workspaces_v1', 'profiles': [
        {'id': 'station', 'program': 'protocol.culs', 'bindings': deck['bindings'], 'routes': routes}]}))
    app = OSApplicationFactory().build(replace(context, workspace_config_path=catalog))
    try:
        result = app.execute(plan, init_state(plan))
        assert result.ok, result.diagnostics
        session = app.host.gateway.port.session
        assert [c for c in session.backend.protocol.commands() if 'with gripper' in c] == [
            f'Moving nest_96_wellplate_200ul_flat to slot {slot} with gripper' for slot in destinations]
        assert len(session.backend.receipts) == 2
        assert session.motion.positions()['assay'] == (destinations or ['D1'])[-1]
    finally:
        app.close()


def test_route_selection_preserves_empty_overrides_and_projects_only_remaining_moves():
    from types import SimpleNamespace
    from culsma_os.program_manager.placement.address_bindings import WorkspaceAddressBindings
    from culsma_os.program_manager.placement.movement_planning import MovementPlanner

    defaults = {'step': [{'labware': 'plate', 'destination': 'D2'}]}
    assert WorkspaceAddressBindings.select_routes(None, defaults) == defaults
    assert WorkspaceAddressBindings.select_routes({'routes': {}}, defaults) == {}
    space = WorkspaceAddressBindings(None, {}, {})
    carrier = SimpleNamespace(labware='plate', carrier_namespace='lab', carrier_id='p', carrier_instance_id=None)
    space.preview = lambda *args: SimpleNamespace(bindings=[carrier])
    snapshot = SimpleNamespace(motion_capabilities={
        'before_steps': defaults, 'destinations': ['D1', 'D2'], 'movable_labware': ['plate']},
        require_motion=lambda: None)
    planner = MovementPlanner(space, snapshot, positions=None, require_known=lambda: None)
    selected = planner.routes_for_step('run', 'step')
    selected[0]['destination'] = 'edited'
    assert planner.routes_for_step('run', 'step')[0]['destination'] == 'D2'
    pending = SimpleNamespace(effect_id='run:step', physical_material_state=dict,
                              prepared=SimpleNamespace(runtime_step=SimpleNamespace(step_id='step')))
    routes = defaults['step'] + [{'labware': 'plate', 'destination': 'D1'}]
    before = {'plate': 'D2'}
    intents, after = planner.project_routes(pending, (), before, 7, routes, start=1)
    assert [(i.step_id, i.source, i.destination, i.position_revision) for i in intents] == [
        ('step/motion/1', 'D2', 'D1', 7)]
    assert before == {'plate': 'D2'} and after == {'plate': 'D1'}


@pytest.mark.parametrize('routes,expected', [(None, 'D2'), ({}, None),
    ({'step':[{'labware':'plate','destination':'D3'}]}, 'D3')])
def test_preview_preserves_program_route_selection(routes, expected):
    import sqlite3
    from types import SimpleNamespace
    from culsma_os.program_manager.placement.preview import WorkspacePreview

    defaults = {'step':[{'labware':'plate','destination':'D2'}]}
    snapshot = SimpleNamespace(labware_geometries={}, motion_capabilities={'before_steps':defaults})
    loading = {'bindings':{}}
    if routes is not None:
        loading['workspace'] = {'bindings':{}, 'routes':routes}
    with sqlite3.connect(':memory:') as connection:
        _, planner = WorkspacePreview.build(connection, snapshot, {'locations':[]}, loading, {})
        moves = planner.routes_for_step('preview', 'step')
        assert [move['destination'] for move in moves] == ([expected] if expected else [])
        assert snapshot.motion_capabilities['before_steps'] == defaults
