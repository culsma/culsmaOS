from tests.support.paths import ROOT
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import ast
import pytest
from culsma.runtime.executor import run
from culsma.runtime.state import init_state
from culsma.driver.stub import StubDriver
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.program_manager.models import RunRequest, PendingEffectGroup
from culsma_os.lifecycle_manager.run.language import LanguageExecution
from culsma_os.program_manager.interactors.preflight import ProgramPreflightInteractor
from tests.support.processing_engine.processing_centrifuge_separation import SeparationContractFixture, BASE, SEP, SOURCE
from tests.support.common import FakeSessionFactory, ProgramFixture
from tests.support.transfer_engine.transfer_matrix import TransferMatrixFixture


@pytest.mark.integration
@pytest.mark.parametrize('typed', [False, True])
def test_preflight_sums_both_effects_without_charging_the_system(tmp_path, monkeypatch, typed):
    from culsma_os.driver_framework.models import ConsumableRequirement
    from tests.support.workspace_manager.manual_update import ManualStockFactory

    class TwoPerEffect:
        def project_transfer(self, intent, bindings, expectations):
            return (), ((ConsumableRequirement('tips', 2),) if typed else {'tips': 2})

    class Fixture(ManualStockFactory):
        def build(self, context):
            port, *rest = super().build(context)
            port.transfer_assessor = self
            return port, *rest

        def assess_transfer(self, intent, bindings, expectations):
            return ()

        def consumable_projection(self, stock):
            return TwoPerEffect()

    app = Fixture().open(tmp_path)
    try:
        app.client.start()
        system = app.system
        state = system.state
        request = ProgramFixture.request()
        def load(count):
            state.update(state.device, {'action':'update', 'request_id':f'box-{count}',
                'resource_id':'tips', 'available_positions':[str(i+1) for i in range(count)]},
                'test', system.lifecycle.reservations.repository, lambda: None)
        load(3)
        previous = state.get()
        db = app.host.material.repository.connection
        def forbidden(*args, **kwargs):
            pytest.fail('A projection may not call device or persistence methods')
        for operation in ('prepare', 'execute', 'restore_consumables', 'restore_supply_loads', 'check_ready'):
            monkeypatch.setattr(app.host.gateway.port, operation, forbidden)
        before = list(db.iterdump())
        def revision():
            return db.total_changes, db.execute('PRAGMA data_version').fetchone()[0]
        version = revision()
        preflight = app.client.execution.host.preflight
        for _ in range(2):
            report, errors = preflight.inspect(request.plan, request.state, 'preview')
            assert report['status'] == 'rejected'
            assert len(errors) == 1 and errors[0].node_id and 'tips' in errors[0].message
            assert errors[0].message.startswith('OS_CONSUMABLES_INSUFFICIENT:')
            assert report['consumables']['tips'] == {'initial': 3, 'required': 4, 'remaining': -1}
            assert revision() == version
        assert state.get() == previous
        assert list(db.iterdump()) == before
        load(4)
        version = revision()
        report, errors = preflight.inspect(request.plan, request.state, 'preview')
        assert report['status'] == 'passed' and not errors
        assert report['consumables']['tips']['remaining'] == 0
        assert state.get()['consumables']['tips']['available_from_records'] == 4
        assert revision() == version
    finally:
        app.close()


@pytest.mark.integration
def test_late_configuration_error_prevents_earlier_motion(tmp_path):
    fixture = SeparationContractFixture(profile=None)
    source = BASE + "d << [s:10uL];" + SEP + "return s;"
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert not result.ok and result.user_result["os"]["status"] == "failed"
        report = result.user_result["os"]["preflight"]
        assert report["status"] == "rejected" and report["checked_effects"] == 2
        assert report["projected_path_complete"]
        assert any("PROCESSING_METHOD_PROFILE_REQUIRED" in d["message"] for d in report["diagnostics"])
        assert not fixture.port.executions and not fixture.port.transfers and not fixture.port.processing
        connection = app.host.material.repository.connection
        for table in ("os_attempts", "os_evidence"):
            # A failed admission must not manufacture hardware attempts or material registration.
            assert connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert "registered_material" not in result.user_result["os"]
    finally:
        app.close()


@pytest.mark.integration
def test_collects_errors_without_device_or_storage_calls(tmp_path, monkeypatch):
    fixture = SeparationContractFixture(profile=None)
    source = BASE + SEP + "agit(sample=s,mode=shake,motion=orbital,rate=500rpm,duration=1s);"
    plan, _, app = fixture.open(tmp_path, source)
    host = app.client.execution.host
    def forbidden(*args, **kwargs):
        raise AssertionError("Preflight reached a device or persistence boundary")
    try:
        monkeypatch.setattr(fixture.port, "prepare", forbidden)
        monkeypatch.setattr(fixture.port, "prepare_processing", forbidden)
        monkeypatch.setattr(fixture.port, "check_ready", forbidden)
        monkeypatch.setattr(app.client.lifecycle.operations.space.repository, "put", forbidden)
        report, diagnostics = host.preflight.inspect(plan, init_state(plan), "preview")
        assert report["checked_effects"] == 2 and report["projected_path_complete"]
        assert len(diagnostics) == 2
        assert "PROCESSING_METHOD_PROFILE_REQUIRED" in diagnostics[0].message
        assert "PROCESSING_MODULE_UNAVAILABLE" in diagnostics[1].message
        assert all(d.node_id for d in diagnostics)
    finally:
        app.close()


@pytest.mark.integration
def test_projection_does_not_change_language_state(tmp_path):
    fixture = SeparationContractFixture()
    plan, _, app = fixture.open(tmp_path)
    state = init_state(plan)
    state.artifacts["material_state"] = {"containers": {}}
    original = deepcopy(state)
    host = app.client.execution.host
    try:
        before = host.codec.dumps(state)
        report, diagnostics = host.preflight.inspect(plan, state, "projection")
        assert not diagnostics and report["status"] == "passed" and report["checked_effects"] == 2
        assert host.codec.dumps(state) == before and state == original
        assert not fixture.port.executions and not fixture.port.transfers
        result = app.execute(plan, state)
        assert result.ok
        assert len(fixture.port.processing) == 1 and len(fixture.port.transfers) == 1
        assert result.state.artifacts["material_state"] == run(plan, StubDriver(), deepcopy(original)).state.artifacts["material_state"]
        data = host.decode_checkpoint(app.client.get_run(result.user_result["os"]["run_id"]).checkpoint)
        assert len(data["confirmed"]) == 2
        assert all("PREFLIGHT" not in record.resolution.code for record in data["confirmed"])
    finally:
        app.close()


@pytest.mark.integration
def test_device_free_queue_uses_worker_preflight(tmp_path):
    fixture = SeparationContractFixture(profile=None)
    plan, _, app = fixture.open(tmp_path, BASE + "d << [s:10uL];" + SEP)
    try:
        checkpoint = LanguageExecution().create(plan, init_state(plan), "queued")
        worker = app.client.execution.host
        data = worker.decode_checkpoint(worker.prepare_next_action(checkpoint))
        assert data["preflight"]["status"] == "rejected"
        assert data["pending"] is None and not data["confirmed"]
        assert not fixture.port.executions
    finally:
        app.close()


@pytest.mark.integration
def test_partial_run_does_not_reproject(tmp_path, monkeypatch):
    fixture = SeparationContractFixture()
    plan, _, app = fixture.open(tmp_path)
    try:
        identity, pending = fixture.waiting(app, plan)
        def forbidden(*args, **kwargs):
            raise AssertionError("Partially executed run was projected again")
        monkeypatch.setattr(app.client.execution.host.preflight, "inspect", forbidden)
        result = app.client.run_until_settled(identity)
        assert result.status == "completed" and len(fixture.port.processing) == 1
    finally:
        app.close()


@pytest.mark.integration
def test_group_projection_preserves_envelope(tmp_path):
    from tests.support.transfer_engine.group_handoff import GroupFixture
    plan, _, app = GroupFixture().build(tmp_path)
    try:
        identity, pending = GroupFixture().pending(app, plan)
        assert isinstance(pending, PendingEffectGroup) and len(pending.members) == 8
        data = app.client.execution.host.decode_checkpoint(app.client.get_run(identity).checkpoint)
        assert data["preflight"]["checked_effects"] == 8 and not data["confirmed"]
        assert not app.host.gateway.port.session.backend.receipts
        assert app.client.run_until_settled(identity).status == "completed"
    finally:
        app.close()


@pytest.mark.integration
def test_no_action_needs_no_transfer_device(tmp_path):
    fixture = FakeSessionFactory()
    app = fixture.open(tmp_path)
    try:
        plan = TransferMatrixFixture().compile('let s=tube(capacity=200uL); s << [s:0uL];', tmp_path)
        preview = app.client.execution.host.preflight
        preview.snapshot = replace(preview.snapshot, supports_transfer=False)
        preview.space.positions = {}  # No physical binding is required for a logical-only effect.
        report, diagnostics = preview.inspect(plan, init_state(plan), "logical")
        assert report["status"] == "passed" and not diagnostics
        assert report["checked_effects"] == 1
    finally:
        app.close()


@pytest.mark.integration
def test_explicit_transfer_capability_and_legacy_defer(tmp_path):
    app = FakeSessionFactory().open(tmp_path)
    try:
        request = ProgramFixture.request()
        preview = app.client.execution.host.preflight
        report, diagnostics = preview.inspect(request.plan, request.state, "legacy")
        assert not diagnostics and any("legacy" in item for item in report["deferred_checks"])
        assert 'transfer consumables' in report['deferred_checks'] and report['consumables'] == {}
        preview.snapshot = replace(preview.snapshot, supports_transfer=False)
        report, diagnostics = preview.inspect(request.plan, request.state, "no-transfer")
        assert report["status"] == "rejected"
        assert any("TRANSFER_DEVICE_UNSUPPORTED" in d.message for d in diagnostics)
    finally:
        app.close()


@pytest.mark.integration
def test_workspace_rejection_before_motion(tmp_path):
    app = FakeSessionFactory().open(tmp_path)
    try:
        app.client.execution.host.preflight.space.positions = {}
        request = ProgramFixture.request()
        result = app.execute(request.plan, request.state)
        assert not result.ok
        assert "WORKSPACE_BINDING_MISSING" in str(result.user_result["os"]["preflight"])
        assert not app.host.gateway.port.executions
    finally:
        app.close()


def test_preflight_architecture():
    root = ROOT / "src/culsma_os"
    tree = ast.parse((root / "program_manager/interactors/preflight.py").read_text())
    imports = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert not any("repositories" in name or name.startswith(("pylabrobot", "culsma_opentrons")) for name in imports)
    calls = {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not calls & {"prepare", "prepare_processing", "record_intent", "ingest", "reconcile", "acquire", "resume"}
    assert "OperationPreflightPort" in (root / "program_manager/models.py").read_text()


@pytest.mark.integration
def test_late_model_error_rejects_without_committing_projection(tmp_path):
    app = FakeSessionFactory().open(tmp_path)
    try:
        plan = TransferMatrixFixture().compile(BASE + "d << [s:10uL]; d << [s:250uL];", tmp_path)
        result = app.execute(plan, init_state(plan))
        assert not result.ok
        report = result.user_result["os"]["preflight"]
        assert report["status"] == "rejected" and not report["projected_path_complete"]
        baseline = run(plan, StubDriver(), init_state(plan))
        expected = {d.code for d in baseline.diagnostics if d.severity == "error"}
        assert expected and expected <= {d["code"] for d in report["diagnostics"]}
        assert not app.host.gateway.port.executions
        assert not result.state.artifacts.get("material_state", {}).get("containers")
    finally:
        app.close()


def test_snapshot_capability_roundtrip_and_legacy_default():
    import json
    from dataclasses import asdict
    from culsma_os.device_manager.models import DeviceConfigurationSnapshot
    from culsma_os.device_manager.repository import SqliteDeviceRepository
    import sqlite3
    connection = sqlite3.connect(":memory:")
    try:
        repository = SqliteDeviceRepository(connection)
        for value in (True, False, None):
            snapshot = DeviceConfigurationSnapshot("fake", "simulation", "r1", (), supports_transfer=value)
            repository.put(snapshot)
            assert repository.get("fake") == snapshot
        legacy = asdict(snapshot)
        del legacy["supports_transfer"]
        assert repository.decode_snapshot(json.dumps(legacy)).supports_transfer is None
        with pytest.raises(ValueError, match="DEVICE_TRANSFER_CAPABILITY_INVALID"):
            replace(snapshot, supports_transfer=1)
    finally:
        connection.close()



@pytest.mark.integration
@pytest.mark.parametrize('spin', [SEP, 'agit(sample=s,mode=centrifuge,drive=500g,duration=1s);'])
def test_unbound_counter_rejected_before_execution(tmp_path, spin):
    fixture = SeparationContractFixture()
    source = BASE.replace('code="BUFFER"', 'code="WATER"') + spin + 'd << [s:10uL];' + spin
    plan, _, app = fixture.open(tmp_path, source)
    try:
        preflight = app.client.execution.host.preflight
        preflight.snapshot.processing_capabilities['centrifuge']['rotor']['balance_labware'] = 'counter'
        report, diagnostics = preflight.inspect(plan, init_state(plan), 'preview')
        assert any('CENTRIFUGE_SAMPLE_LOAD_UNCONFIRMED' in d.message for d in diagnostics)
        assert report['status'] == 'rejected'
        assert not fixture.port.executions
    finally:
        app.close()


@pytest.mark.integration
@pytest.mark.parametrize('extra_uL', [0, 20])
def test_preflight_projects_both_sample_plates(tmp_path, extra_uL):
    from tests.support.common import TestAddress

    class MatchedPlates(SeparationContractFixture):
        def build(self, context):
            port, device, _, _, receipts = super().build(context)
            plates = ['first', 'second']
            capability = {'labware': plates, 'sample_bucket_count': 2}
            device = replace(device, processing_capabilities={'centrifuge': {'rotor': capability}},
                             labware_geometries={plate: (8, 12) for plate in plates})
            bindings = {'entry.s0::alloc': TestAddress('source', '1'),
                        'entry.s2::well::A1::alloc': TestAddress('first', 'A1'),
                        'entry.s5::well::A1::alloc': TestAddress('second', 'A1')}
            limits = {(b.labware, b.well): 2200 for b in bindings.values()}
            port.set_layout(limits, plates)
            return port, device, bindings, limits, receipts

    source = """
        let water = tube(capacity=2mL, load=[content(kind=chemical,type=solvent,code="WATER"):500uL]);
        let p = plate(format=PlateFormat.WELL_96, capacity=2200uL);
        let a = p[A1];
        let q = plate(format=PlateFormat.WELL_96, capacity=2200uL);
        let b = q[A1];
        a << [water:200uL];
        b << [water:200uL];
        agit(sample=a,mode=centrifuge,drive=1200g,duration=10s);
        let both = group([b[0], a[0]]);
        agit(sample=both,mode=centrifuge,drive=1200g,duration=10s);
    """
    if extra_uL:
        source = source.replace('let both', f'a << [water:{extra_uL}uL]; let both')
    plan, _, app = MatchedPlates().open(tmp_path, source)
    try:
        report, diagnostics = app.client.execution.host.preflight.inspect(plan, init_state(plan), 'preview')
        if extra_uL:
            assert len(diagnostics) == 1 and '20 mg exceeds 0 mg' in diagnostics[0].message
            assert len(report['centrifuge_balance_estimates']) == 1
            assert report['centrifuge_balance_estimates'][0]['step_id'] != diagnostics[0].node_id
            return
        assert not diagnostics
        single, cycle = report['centrifuge_balance_estimates']
        assert single['rotor_loading']['roles'] == {'0': 'sample', '1': 'counterbalance'}
        assert single['rotor_loading']['buckets'] == cycle['rotor_loading']['buckets']
        assert cycle['bucket_roles'] == ['sample', 'sample']
        assert cycle['projected_difference_uL'] == {'A1': 0}
    finally:
        app.close()


@pytest.mark.integration
@pytest.mark.parametrize('spin', [SEP, 'agit(sample=s,mode=centrifuge,drive=500g,duration=1s);'])
def test_each_spin_checks_the_material_state_at_its_own_entry(tmp_path, spin):
    fixture = SeparationContractFixture()
    liquid = 'load=[content(kind=chemical,type=solvent,code="WATER"):50uL]'
    source = f'let s=tube(capacity=200uL,{liquid}); let d=tube(capacity=200uL,{liquid});'
    plan, _, app = fixture.open(tmp_path, source + spin + 'd << [s:10uL];' + spin)
    try:
        preflight = app.client.execution.host.preflight
        rotor = preflight.snapshot.processing_capabilities['centrifuge']['rotor']
        rotor.update(labware=['loaded', 'receiver'], sample_bucket_count=2)
        report, diagnostics = preflight.inspect(plan, init_state(plan), 'preview')
        first, = report['centrifuge_balance_estimates']
        assert first['target_water_mass_g'] == .050
        assert first['projected_difference_mg'] == 0
        error, = diagnostics
        assert error.node_id != first['step_id']
        assert '20 mg exceeds 0 mg' in error.message
        assert not fixture.port.executions
    finally:
        app.close()
