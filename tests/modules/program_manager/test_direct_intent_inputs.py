"""Small semantic inputs and configuration generation do not start a simulator."""
import json

import pytest

from tests.support.program_manager.pending import pending_before_operation
from tests.support.processing_engine.processing_magnetic import MagneticFixture
from tests.support.processing_engine.processing_agitation import AgitationFixture
from tests.support.processing_engine.processing_thermal import ThermalFixture
from tests.support.processing_engine.processing_thermocycler import ThermocyclerFixture
from tests.support.integration.framework_protocol import FrameworkProtocolFixture
from tests.support.integration.flex_workstation import FlexWorkstationFixture
from tests.support.integration.magnetic_buffer_exchange import BufferExchangeFixture
from tests.support.integration.flex_buffer_exchange import FlexBufferExchangeFixture
from tests.support.workspace_manager.magnetic_block import BlockFixture
from tests.support.workspace_manager.heater_shaker_docking import HeaterShakerDockingFixture
from tests.support.workspace_manager.labware_motion import MotionFixture
from tests.support.device_manager.system_configuration import ConfigurationFixture
from tests.support.transfer_engine.transfer_no_action import NoActionFixture


def test_pending_input_follows_prior_semantic_effect_without_device(tmp_path):
    source = ('let a=tube(capacity=200uL,load=[content(kind=formulation,type=buffer,code="PBS"):100uL]); '
              'let b=tube(capacity=200uL); b << [a:20uL]; b << [a:30uL];')
    pending = pending_before_operation(tmp_path, source, 'Mutation', occurrence=2)
    assert sorted(c['volume_uL'] for c in pending.before_material_state['containers'].values()) == [20, 80]
    with pytest.raises(AssertionError, match='No pending sep'):
        pending_before_operation(tmp_path, source, 'sep')


@pytest.mark.parametrize('fixture, module, arguments', [
    (MagneticFixture, 'magnet', {}), (AgitationFixture, 'shaker', {}),
    (ThermalFixture, 'temperature', {}), (ThermocyclerFixture, 'cycler', {}),
    (FrameworkProtocolFixture, None, {}), (FlexWorkstationFixture, 'shaker', {}),
    (BufferExchangeFixture, 'magnet', {}), (FlexBufferExchangeFixture, 'magnet', {}),
    (BlockFixture, 'magnet', {}), (HeaterShakerDockingFixture, 'heater', {}),
    (MotionFixture, None, {}), (ConfigurationFixture, None, {}),
    (NoActionFixture, None, {'body': 'target << [source:50uL];'}),
])
def test_cli_inputs_are_prepared_without_opening_a_host(tmp_path, fixture, module, arguments):
    plan, context = fixture().prepare(tmp_path, **arguments)
    assert plan.plans and context.driver_name == 'opentrons-simulator'
    configuration = json.loads(context.config_path.read_text())
    assert configuration['bindings']
    if module is not None:
        assert module in configuration['modules']
    assert not context.database_path.exists()
