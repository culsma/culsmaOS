"""Apply a Hamilton configuration through the resident and restore it after restart."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
import pytest
from culsma_os.program_manager.adapters.resident import ResidentClientAdapter
from tests.support.paths import ROOT


@contextmanager
def running_hamilton_station(directory, configuration):
    endpoint = Path('/tmp') / ('ham-upgrade-' + uuid4().hex[:12] + '.sock')
    client = ResidentClientAdapter(endpoint, 3)
    with (directory/'resident.log').open('a') as log:
        process = subprocess.Popen([sys.executable, '-c',
            'from culsma_os.cli import CulsmaOSCLI; CulsmaOSCLI.main()',
            'serve', '--socket', str(endpoint), '--driver', 'hamilton-local',
            '--driver-config', str(configuration), '--host-db', str(directory/'os.sqlite3'),
            '--artifacts-dir', str(directory/'runs')], stdout=log, stderr=log)
        try:
            for _ in range(200):
                assert process.poll() is None, (directory/'resident.log').read_text()
                if endpoint.exists():
                    status = client.execute({'action':'configuration-status'})
                    if status['host']['status'] == 'ready':
                        break
                time.sleep(.1)
            else:
                raise AssertionError('Resident startup timed out')
            yield client
        finally:
            if process.poll() is None:
                try:
                    client.execute({'action':'shutdown'})
                    process.wait(timeout=10)
                finally:
                    if process.poll() is None:
                        process.terminate()
                        process.wait(timeout=5)


def apply_station_configuration(client, configuration, request_id):
    before = client.execute({'action':'configuration-status'})
    digest = sha256(json.dumps(configuration,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    client.execute({'action':'configure','request_id':request_id,'driver':'hamilton-local',
        'configuration':configuration, 'configuration_fingerprint':before['active']['fingerprint'],
        'configuration_origin':{'draft_id':request_id,'revision':1,'title':'Hamilton local station',
                                'fingerprint':digest}})
    for _ in range(200):
        status = client.execute({'action':'configuration-status'})
        if status['receipt']['status'] == 'applied' and status['host']['status'] == 'ready':
            return status
        assert status['receipt']['status'] not in {'failed','interrupted'}, status
        time.sleep(.1)
    raise AssertionError('Configuration application timed out')


@pytest.mark.integration
def test_old_active_snapshot_is_upgraded_and_restored(tmp_path, monkeypatch):
    pytest.importorskip('culsma_driver_hamilton')
    bundle = ROOT/'examples/hamilton-local-workstation'
    for name, value in {
        'CULSMA_HAMILTON_LOCAL_LOADOUT': bundle/'defaults/loadout.json',
        'CULSMA_HAMILTON_LOCAL_MAGNETIC_LOADOUT': bundle/'profiles/magnetic/loadout.json',
        'CULSMA_HAMILTON_LOCAL_WORKSPACE': tmp_path/'local-model',
    }.items():
        monkeypatch.setenv(name,str(value))
    new = json.loads((bundle/'defaults/deck.json').read_text())
    assert 'bindings' not in new and 'execution_strategy' not in new
    old = json.loads(json.dumps(new))
    old['bindings'] = {'entry.s0::alloc': {'labware':'removed_vessel', 'well':'1'}}
    old.pop('processing')
    old['execution']['capacities_uL'].pop('DWP96_E2')
    old['well_positions'].pop('DWP96_E2')
    startup = tmp_path/'deck.json'
    startup.write_text(json.dumps(old))
    with running_hamilton_station(tmp_path,startup) as client:
        apply_station_configuration(client,old,'old-saved-snapshot')
    with running_hamilton_station(tmp_path,startup) as client:
        old_status = client.execute({'action':'configuration-status'})
        assert old_status['active']['origin']['draft_id'] == 'old-saved-snapshot'
        updated = apply_station_configuration(client,new,'new-bundled-configuration')
        assert updated['active']['fingerprint'] != old_status['active']['fingerprint']
    with running_hamilton_station(tmp_path,startup) as client:
        restored = client.execute({'action':'configuration-status'})
        assert restored['active'] == updated['active']
        assert restored['receipt']['status'] == 'applied'
    assert json.loads(startup.read_text()) == old
    import sqlite3
    with sqlite3.connect(tmp_path/'os.sqlite3') as database:
        record = json.loads(database.execute('SELECT record FROM os_active_configuration').fetchone()[0])
        assert json.loads(Path(record['config_path']).read_text()) == new
        assert database.execute('SELECT count(*) FROM os_configuration_activations').fetchone()[0] == 2
