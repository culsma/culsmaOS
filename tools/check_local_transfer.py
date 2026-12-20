"""Exercise the installed Transfer example with its exact default configuration."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def read_simulation_state(workspace):
    """A fresh smoke run must produce one ledger, regardless of driver partitioning."""
    ledgers = list(workspace.rglob('simulation.json'))
    if len(ledgers) != 1:
        raise AssertionError(f'Expected one simulation ledger in {workspace}, found {ledgers}')
    return json.loads(ledgers[0].read_text(encoding='utf-8'))['state']


def run_transfer(defaults, output):
    defaults, output = Path(defaults).resolve(), Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    environment = dict(os.environ, CULSMA_HAMILTON_LOCAL_WORKSPACE=str(output / 'local-model'),
                       CULSMA_HAMILTON_LOCAL_LOADOUT=str(defaults / 'loadout.json'),
                       CULSMA_OS_STATION_ROOT=str(output / 'stations'),
                       CULSMA_HAMILTON_HEAD96_LAYOUT_DIR=str(output / 'layouts'))
    common = ['--driver', 'hamilton-local', '--driver-config', str(defaults / 'deck.json'),
              '--host-db', str(output / 'os.sqlite3'), '--artifacts-dir', str(output / 'runs')]
    invoke_cli('run', str(defaults / 'transfer.culs'), common, [], environment, output)
    receipt = output / 'runs/result.json'
    if not receipt.is_file():
        raise AssertionError((output / 'run-result.txt').read_text())
    run_id = json.loads(receipt.read_text())['os']['run_id']
    plan = invoke_cli('setup', run_id, common, ['--action', 'show'], environment, output)
    for action in ('begin', 'confirm'):
        invoke_cli('setup', run_id, common,
                   ['--action', action, '--fingerprint', plan['fingerprint'], '--acknowledge'],
                   environment, output)
    result = invoke_cli('resume', run_id, common, [], environment, output)
    if result.get('status') != 'completed':
        raise AssertionError(result.get('error', result))
    report = invoke_cli('status', run_id, common, ['--report'], environment, output)
    execution = report['result']['execution']
    assert execution['completed_steps'] == execution['total_steps'] == 13, execution
    state = read_simulation_state(output / 'local-model')
    volumes = {well: float(state['vessels'][state['aliases']['DWP96_E4/' + well]]['volume_uL'])
               for well in ('A1', 'A2', 'A3')}
    assert volumes == {'A1': 100, 'A2': 100, 'A3': 100}, volumes
    return {'run_id': run_id, 'status': result['status'], 'steps': execution['completed_steps'],
            'volumes_uL': volumes, 'hardware_dispatched': False}


def invoke_cli(command, target, common, arguments, environment, output):
    result = subprocess.run([sys.executable, '-c',
                             'from culsma_os.cli import CulsmaOSCLI; CulsmaOSCLI.main()',
                             command, target, *common, *arguments],
                            capture_output=True, text=True, env=environment, timeout=120)
    suffix = arguments[1] if len(arguments) > 1 else 'result'
    (output / (command + '-' + suffix + '.txt')).write_text(result.stdout + result.stderr)
    if command != 'run' and result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return json.loads(result.stdout) if result.stdout.startswith('{') else {}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--defaults', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    options = parser.parse_args()
    print(json.dumps(run_transfer(options.defaults, options.output)))
