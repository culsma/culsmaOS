"""Saved water protocols through the OS and driver; no VENUS or hardware IO."""
import json
import socket
import subprocess
from hashlib import sha256

import pytest

from culsma_os.program_manager.interactors.compilation import CompilationInteractor
from culsma_os.program_manager.models import HostBuildContext, RunRequest
from tests.support.integration.hamilton import HamiltonOperationTestBackend
from tests.support.integration.hamilton_setup import SetupFixture
from tests.support.paths import ROOT, HAMILTON_TRANSFER


@pytest.mark.parametrize('name,volumes,models', [
    ('01-tip-switch', [5, 150, 5], ['TIP_50ulF_L.rck', 'ST_L.rck', 'TIP_50ulF_L.rck']),
    ('02-small-transfer', [5], ['TIP_50ulF_L.rck']),
    ('02b-small-transfer-known-fill', [200, 5], ['ST_L.rck', 'TIP_50ulF_L.rck']),
    ('03-mix-five', [205, 150, 150, 150, 150, 150], ['ST_L.rck'] * 6),
])
def test_saved_water_program_preserves_planned_volumes_and_tip_models(tmp_path, monkeypatch, name, volumes, models):
    pytest.importorskip('culsma_driver_hamilton')
    def forbidden(*args, **kwargs):
        pytest.fail('Offline verification attempted external IO')
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    original = json.loads((HAMILTON_TRANSFER / 'setup.json').read_text())
    layout, execution = original['layout'], original['execution']
    layout['labware']['tips']['model'] = 'TIP_50ulF_L.rck'
    layout['labware']['large_tips'] = dict(model='ST_L.rck', carrier='tips_carrier', site='2')
    execution['channel'].update(min_volume_uL=1, max_volume_uL=1000)
    execution['tip_methods'] = {
        'TIP_50ulF_L.rck': dict(min_volume_uL=1, max_volume_uL=50,
                              liquid_class='Tip_50ulFilter_Water_DispenseJet_Empty'),
        'ST_L.rck': dict(min_volume_uL=10, max_volume_uL=300,
                        liquid_class='StandardVolume_Water_DispenseJet_Empty'),
    }
    execution['tips']['available_positions'] = ['tips/1', 'tips/2', 'large_tips/1', 'large_tips/2']
    execution['pipetting']['mix_with_dispense_tip'] = True
    bindings = {'entry.s0::alloc': dict(labware='source_vessel', well='1'),
                'entry.s1::alloc': dict(labware='destination_plate', well='1')}
    # Keep the old bindings as regression input, but supply real independent vessels.
    for site in range(2, 4 if name == '02b-small-transfer-known-fill' else 3):
        identity = f'vessel_{site}'
        layout['labware'][identity] = {**layout['labware']['source_vessel'], 'site': str(site)}
        execution['capacities_uL'][identity] = 60000
    well_positions = {}
    if name == '02b-small-transfer-known-fill':
        bindings['entry.s2::alloc'] = dict(labware='destination_plate', well='2')
    if name == '03-mix-five':
        layout['carriers']['plates']['model'] = 'CAR_HHS_3DWP'
        layout['carriers']['tips_carrier']['track'] = '12'
        layout['labware']['destination_plate']['model'] = 'ABg_96_VB_DWP_2200ul'
        bindings = {'entry.s0::alloc': bindings['entry.s0::alloc'],
                    'entry.s2::well::A1::alloc': dict(labware='destination_plate', well='A1')}
        execution['capacities_uL']['destination_plate'] = 2200
        well_positions['destination_plate'] = {
            f'{row}{column}': f'{row}{column}' for row in 'ABCDEFGH' for column in range(1, 13)
        }
    config = dict(schema='culsma_hamilton_device_v1', device_id='water-offline-contract',
                  mode='simulation', layout=layout,
                  execution=execution, bindings=bindings, well_positions=well_positions, agent={})
    cfg = tmp_path / 'device.json'
    cfg.write_text(json.dumps(config))
    source = ROOT / 'examples/hamilton-pipetting-verification' / (name + '.culs')
    digest = sha256(source.read_bytes()).hexdigest()
    compiled = CompilationInteractor().compile([source])
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(HostBuildContext(tmp_path / 'os.sqlite3', 'hamilton-agent', cfg,
        tmp_path / 'artifacts', station_id=name, station_root=tmp_path / 'station'), backend)
    try:
        app.client.start()
        run = app.client.submit_run(RunRequest(compiled.plan, compiled.state))
        app.client.run_until_settled(run)
        assert app.client.get_run(run).error is None, app.client.result(run)
        loading = app.client.setup_plan(run)
        app.client.begin_setup(run, loading['fingerprint'])
        app.client.confirm_setup(run, loading['fingerprint'], True, 'simulation_fixture')
        result = app.client.run_until_settled(run)
        assert result.status == 'completed', result.error
        selections = [row for prepared, _ in backend.calls for row in prepared.report.get('tip_selections', [])]
        assert [row['volume_uL'] for row in selections] == volumes
        assert [row['model'] for row in selections] == models
        if name == '03-mix-five':
            reports = [json.loads(a.content) for prepared, _ in backend.calls
                       for a in prepared.artifacts if a.name == 'continuous-mixing.json']
            groups = [g for report in reports for g in report['groups']]
            assert len(groups) == 1
            assert groups[0]['cycles'] == 5 and groups[0]['volume_uL'] == 150
            assert groups[0]['main_aspiration_uL'] == 0
            assert len(groups[0]['step_ids']) == 5
        assert sha256(source.read_bytes()).hexdigest() == digest
    finally:
        app.close()
