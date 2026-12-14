"""The Windows smoke check reads exactly one result from its private workspace."""
import json

import pytest

from tools.check_local_transfer import read_simulation_state


def test_smoke_finds_scoped_ledger_and_rejects_missing_or_ambiguous_results(tmp_path):
    workspace = tmp_path / 'local-model'
    (tmp_path / 'simulation.json').write_text('{}')
    with pytest.raises(AssertionError, match='Expected one simulation ledger'):
        read_simulation_state(workspace)
    ledger = workspace / 'station-local/simulator-local_model/device-example/runs/run1/simulation.json'
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({'state': {'revision': 7}}))
    assert read_simulation_state(workspace) == {'revision': 7}
    (workspace / 'simulation.json').write_text('{}')
    with pytest.raises(AssertionError, match='Expected one simulation ledger'):
        read_simulation_state(workspace)
