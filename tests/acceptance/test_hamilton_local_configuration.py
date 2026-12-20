"""Exercise both Hamilton local scopes through the shipped CLI entry points."""
import importlib.util
import json
import os
import subprocess
import sys

import pytest

from tests.support.paths import ROOT


BUNDLE = ROOT / 'examples/hamilton-local-workstation'


@pytest.fixture(scope='module')
def local_configuration(tmp_path_factory):
    pytest.importorskip('culsma_driver_hamilton')
    spec = importlib.util.spec_from_file_location('configuration_check', ROOT / 'tools/check_hamilton_local_configuration.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    run = tmp_path_factory.mktemp('local-configuration') / 'run'
    result = module.run_local_configuration(BUNDLE, run)
    ledger, = (run / 'local-model').rglob('simulation.json')
    return module, result, json.loads(ledger.read_text())['simulation_loadout']


@pytest.mark.integration
def test_local_configuration_completes_two_plate_heat_and_magnet_run(local_configuration):
    _, result, _ = local_configuration
    assert result['status'] == 'completed'
    assert result['execution']['completed_steps'] == result['execution']['total_steps'] == 13
    assert result['hardware_dispatched'] is False
    assert result['final_volumes_uL']['loading:T40_EPI2ML_BLUE/2'] == '50.0'


@pytest.mark.integration
def test_language_cli_resumes_confirmed_processing_on_persistent_virtual_station(tmp_path, local_configuration):
    module, _, initial_loadout = local_configuration
    # Use the same initial inventory, never the isolated run's final state.
    loadout = tmp_path / 'initial.json'
    loadout.write_text(json.dumps(initial_loadout))
    model = tmp_path / 'station-model'
    artifacts = tmp_path / 'artifacts'
    deck = BUNDLE / 'defaults/deck.json'
    assert json.loads(deck.read_text())['execution_selection'] == {'mode': 'simulation', 'simulator': 'local_model'}
    env = dict(os.environ,
               CULSMA_HAMILTON_LOCAL_LOADOUT=str(BUNDLE / 'defaults/loadout.json'),
               CULSMA_HAMILTON_LOCAL_MAGNETIC_LOADOUT=str(loadout),
               CULSMA_HAMILTON_LOCAL_WORKSPACE=str(model),
               CULSMA_OS_STATION_ROOT=str(tmp_path / 'stations'))
    common = ['--driver', 'hamilton-venus', '--driver-config', str(deck), '--artifacts-dir', str(artifacts)]
    run = subprocess.run([sys.executable, '-m', 'culsma', 'run', str(BUNDLE / 'configuration-check.culs'),
                          *common, '--json'], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 1, run.stderr
    record = json.loads(run.stdout)['report']['os']
    assert record['status'] == 'awaiting_setup'
    assert record['setup']['phase'] == 'planned'
    assert not list(model.rglob('simulation.json'))
    run_id = record['run_id']
    common.extend(['--host-db', str(artifacts / 'culsma-os.sqlite3')])
    plan = module.invoke_local_cli('setup', run_id, common, ['--action', 'show'], env, tmp_path)
    for action in ('begin', 'confirm'):
        module.invoke_local_cli('setup', run_id, common,
            ['--action', action, '--fingerprint', plan['fingerprint'], '--acknowledge'], env, tmp_path)
    result = module.invoke_local_cli('resume', run_id, common, [], env, tmp_path)
    assert result['run_id'] == run_id
    assert result['status'] == 'completed'
    report = module.invoke_local_cli('status', run_id, common, ['--report'], env, tmp_path)
    assert report['run_id'] == run_id
    assert report['result']['execution']['completed_steps'] == 13
    ledger, = model.rglob('simulation.json')
    station = json.loads(ledger.read_text())
    assert 'simulation_loadout' not in station
    assert station['state']['hhs_cycle_count'] == 1
