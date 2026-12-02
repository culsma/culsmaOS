"""Exercise the shipped local station through the normal OS run/setup/resume path."""
import importlib.util
import pytest
from tests.support.paths import ROOT


@pytest.mark.integration
def test_local_configuration_completes_two_plate_heat_and_magnet_run(tmp_path):
    pytest.importorskip('culsma_driver_hamilton')
    spec = importlib.util.spec_from_file_location('configuration_check', ROOT/'tools/check_hamilton_local_configuration.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.run_local_configuration(ROOT/'examples/hamilton-local-workstation', tmp_path/'run')
    assert result['status'] == 'completed'
    assert result['execution']['completed_steps'] == result['execution']['total_steps'] == 13
    assert result['hardware_dispatched'] is False
    assert result['final_volumes_uL']['loading:T40_EPI2ML_BLUE/2'] == '50.0'
