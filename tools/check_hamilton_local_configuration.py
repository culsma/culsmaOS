"""Check external Hamilton configuration with an isolated, explicitly local OS run."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from decimal import Decimal


def run_local_configuration(bundle, output, program='configuration-check.culs'):
    from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
    from culsma_driver_hamilton.labware_profiles.catalogue import LabwareProfiles
    profiles = FileHamiltonHardwareProfileRepository()
    profile_versions = 0
    for identity, entry in profiles.index.items():
        for version in [entry, *entry.get('previous', [])]:
            profiles.read(profiles.reference(identity, version['revision']))
            profile_versions += 1
    labware = LabwareProfiles()
    for identity in labware.records:
        labware.read(labware.path(identity))
    bundle, output = Path(bundle).resolve(), Path(output).resolve()
    configuration = json.loads((bundle / 'defaults/deck.json').read_text())
    assert configuration['execution_selection'] == {'mode': 'simulation', 'simulator': 'local_model'}
    output.mkdir(parents=True, exist_ok=False)
    environment = dict(os.environ,
        CULSMA_HAMILTON_LOCAL_LOADOUT=str(bundle / 'defaults/loadout.json'),
        CULSMA_HAMILTON_LOCAL_MAGNETIC_LOADOUT=str(bundle / 'profiles/magnetic/loadout.json'),
        CULSMA_HAMILTON_LOCAL_WORKSPACE=str(output / 'local-model'),
        CULSMA_OS_STATION_ROOT=str(output / 'stations'))
    common = ['--driver', 'hamilton-local', '--driver-config', str(bundle / 'defaults/deck.json'),
              '--host-db', str(output / 'os.sqlite3'), '--artifacts-dir', str(output / 'runs')]
    invoke_local_cli('run', str(bundle / program), common, [], environment, output)
    receipt = json.loads((output / 'runs/result.json').read_text())
    run_id = receipt['os']['run_id']
    plan = invoke_local_cli('setup', run_id, common, ['--action', 'show'], environment, output)
    for action in ('begin', 'confirm'):
        invoke_local_cli('setup', run_id, common,
            ['--action', action, '--fingerprint', plan['fingerprint'], '--acknowledge'], environment, output)
    result = invoke_local_cli('resume', run_id, common, [], environment, output)
    if result.get('status') != 'completed':
        raise AssertionError(result)
    report = invoke_local_cli('status', run_id, common, ['--report'], environment, output)
    execution = report['result']['execution']
    receipt, = (output / 'local-model').rglob('simulation.json')
    simulation = json.loads(receipt.read_text())
    state = simulation['state']
    volumes = {name: Decimal(vessel['volume_uL']) for name, vessel in state['vessels'].items()
               if Decimal(vessel['volume_uL'])}
    if program == 'configuration-check.culs':
        expected_locations = {'DWP96_E2/A1': Decimal(100), 'DWP96_E4/A1': Decimal(150),
                              'T40_EPI2ML_BLUE/1': Decimal(100), 'T40_EPI2ML_BLUE/2': Decimal(50)}
        expected = {state['aliases'][location]: amount for location, amount in expected_locations.items()}
        assert volumes == expected, volumes
        assert state['hhs_cycle_count'] == 1
        assert Decimal(state['virtual_time_seconds']) == 305
    elif program == 'pm180.culs':
        assert execution['completed_steps'] == 45
        sample = plan['bindings']['entry.s7::well::F4::alloc']
        sample_location = f"{sample['labware']}/{sample['well']}"
        events = [event for attempt in simulation['attempts'].values() for event in attempt['events']]
        draw = [event for event in events if event['kind'] == 'aspirate'
                and event['location'] == sample_location
                and Decimal(event['volume_uL']) == 160]
        assert len(draw) == 1, draw
        assert draw[0]['parameters']['capacitiveLLD'] == '0'
        assert Decimal(draw[0]['parameters']['liquidHeight']) > 0
    else:
        assert sorted(volumes.values()) == sorted([Decimal(560), Decimal(80),
                                                   *map(Decimal, range(10, 81, 10))]), volumes
        events = [event for attempt in simulation['attempts'].values() for event in attempt['events']]
        assert {event['channel'] for event in events if event['kind'] == 'aspirate'} == set(range(1, 9))
        assert any(len({event['channel'] for event in events
                        if event['kind'] == 'dispense' and event['line'] == line}) == 8
                   for line in {event['line'] for event in events if event['kind'] == 'dispense'})
    assert not state['tip_attached'] and state['magnetic_producer'] is None
    assert all(state['plate_locations'][plate] == 'deck:' + plate for plate in ('DWP96_E2', 'DWP96_E4'))
    summary = {'status': result['status'], 'run_id': run_id, 'hardware_dispatched': False,
               'execution': execution,
               'verified_profile_versions': profile_versions,
               'verified_labware_models': len(labware.records),
               'final_volumes_uL': {name: str(amount) for name, amount in volumes.items()},
               'virtual_time_seconds': state['virtual_time_seconds']}
    (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    return summary


def invoke_local_cli(command, target, common, arguments, environment, output):
    result = subprocess.run([sys.executable, '-c',
        'from culsma_os.cli import CulsmaOSCLI; CulsmaOSCLI.main()', command, target, *common, *arguments],
        capture_output=True, text=True, env=environment, timeout=120)
    suffix = arguments[1] if len(arguments) > 1 else 'result'
    (output / (command + '-' + suffix + '.txt')).write_text(result.stdout + result.stderr)
    if command != 'run' and result.returncode:
        try:
            reply = json.loads(result.stdout)
            message = reply.get('error', str(reply)[:500])
        except ValueError:
            message = (result.stdout + result.stderr)[-1500:]
        raise AssertionError(message)
    return json.loads(result.stdout) if result.stdout.startswith('{') else {}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--program', choices=['configuration-check.culs', 'pm180.culs', 'multichannel/columns.culs'], default='configuration-check.culs')
    args = parser.parse_args()
    print(json.dumps(run_local_configuration(args.bundle, args.output, args.program)))
