from dataclasses import replace
from types import SimpleNamespace
import pytest

from culsma.runtime.state import init_state
from culsma_os.device_manager.instruments.incubator.interactors import IncubatorExecutionPreparationInteractor
from culsma_os.device_manager.instruments.execution_models import ThermalHoldIntent, ProcessingMaterialVolume
from culsma_os.device_manager.layout.models import ResolvedContainerRef
from tests.support.processing_engine.plate_rounds import FourPlates


class IncubationFixture(FourPlates):
    capacity = 1

    def build(self, context):
        port, device, slots, limits, mapper = super().build(context)
        cap = {'instrument_kind': 'incubator', 'labware': list('ABCD'), 'plates_per_round': self.capacity,
               'environment_conditions': {'co2': {'unit': '%', 'minimum': 0, 'maximum': 100}}}
        return port, replace(device, processing_capabilities={'thermal_hold': {'cabinet': cap}}), slots, limits, mapper


@pytest.mark.integration
@pytest.mark.parametrize(('capacity', 'sizes'), [(1, [1, 1, 1]), (2, [2, 1]), (3, [3])])
def test_protocol_holds_every_plate_for_full_interval(tmp_path, capacity, sizes):
    names = 'abc'
    source = '\n'.join([
        'let water=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):1000uL]);',
        *(f'let p{n}=plate(format=PlateFormat.WELL_96,capacity=2200uL); let {n}=p{n}[A1];' for n in names),
        *(f'{n} << [water:200uL];' for n in names),
        'let samples=group([a[0],b[0],c[0]]);',
        'with env(thermal=37C,co2=5%,duration=10s){hold(sample=samples);}'])
    fixture = IncubationFixture()
    fixture.capacity = capacity
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert result.ok, result.user_result
        method, = [method for method, _ in fixture.port.executions]
        holds = [op.intent for op in method.operations if isinstance(op.intent, ThermalHoldIntent)]
        assert [len(h.targets) for h in holds] == sizes
        assert len({t for h in holds for t in h.targets}) == 3
        assert all((h.duration_seconds, h.temperature_celsius, h.environment_conditions[0].value)
                   == (10, 37, 5) for h in holds)
        assert all(len(h.material_volumes) == len(h.targets) for h in holds)
    finally:
        app.close()


def test_interleaved_wells_stay_on_their_plate():
    refs = tuple(ResolvedContainerRef(str(i)) for i in range(3))
    bindings = [SimpleNamespace(reference=r, labware=p) for r, p in zip(refs, 'ABA')]
    layout = SimpleNamespace(bindings=bindings)
    hold = ThermalHoldIntent('hold', refs, 37, 10, tuple(ProcessingMaterialVolume(r, i) for i, r in enumerate(refs)))
    planner = IncubatorExecutionPreparationInteractor.plan_rounds
    plan, _ = planner(hold, layout, {}, {'plates_per_round': 1})
    assert plan.intents[0].targets == (refs[0], refs[2])
    assert [v.volume_uL for v in plan.intents[0].material_volumes] == [0, 2]
    with pytest.raises(ValueError, match='CAPACITY_INVALID'):
        planner(hold, layout, {}, {'plates_per_round': 0})


def test_incubator_module_selection_respects_labware_and_exposure():
    refs = tuple(ResolvedContainerRef(str(i)) for i in range(3))
    hold = ThermalHoldIntent('hold', refs[:2], 37, 10)
    cap = {'instrument_kind': 'incubator', 'plates_per_round': 1, 'labware': ['P', 'Q']}
    device = SimpleNamespace(processing_modules=lambda _: {'cabinet': cap})
    policy = IncubatorExecutionPreparationInteractor(None)
    bindings = [SimpleNamespace(reference=r, labware=p) for r, p in zip(refs, ['P','Q','Q'])]
    layout = SimpleNamespace(bindings=bindings[:2])
    assert policy.select_module(hold, layout, device, None)[2] == 'cabinet'
    with pytest.raises(ValueError, match='COLLATERAL_EXPOSURE'):
        policy.select_module(hold, SimpleNamespace(bindings=bindings), device, None)
    cap['labware'] = ['P']
    with pytest.raises(ValueError, match='MODULE_SCOPE'):
        policy.select_module(hold, layout, device, None)
