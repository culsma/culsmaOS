from dataclasses import replace
from types import SimpleNamespace
import pytest
from culsma.runtime.state import init_state
from culsma_os.scheduler.rounds.planning import ProcessingPoolPlanner
from culsma_os.driver_framework.models import DeviceRounds
from culsma_os.device_manager.instruments.execution_models import OrbitalShakeIntent
from culsma_os.device_manager.instruments.execution import InstrumentExecutionRouterInteractor
from culsma_os.device_manager.instruments.shaker.interactors import ShakerExecutionPreparationInteractor
from tests.support.processing_engine.plate_rounds import ShakerFixture


def pool_fixture(count=4, plates='ABCDEFG'):
    owner = ShakerExecutionPreparationInteractor(None)
    router = InstrumentExecutionRouterInteractor({'orbital_shake': owner})
    modules = {f'hhs{i}': {'labware':list(plates), 'plates_per_round':1} for i in range(count)}
    layout = SimpleNamespace(bindings=tuple(SimpleNamespace(reference=p,labware=p,well='A1') for p in plates))
    intent = OrbitalShakeIntent('shake',tuple(plates),500,10)
    return router, modules, layout, intent


@pytest.mark.parametrize('count,capacity,sizes', [
    (2,1,[1]*7), (4,1,[1]*7), (2,2,[2,2,2,1]),
    (2,{'hhs0':1,'hhs1':2},[1,2,1,2,1]),
])
def test_configuration_controls_module_count_capacity_and_overflow(count, capacity, sizes):
    router, modules, layout, intent = pool_fixture(count)
    for name,cap in modules.items():
        cap['plates_per_round'] = capacity[name] if isinstance(capacity,dict) else capacity
    result = ProcessingPoolPlanner().plan(intent,layout,SimpleNamespace(processing_modules=lambda _:modules),router)
    assert [len(r.targets) for r in result.intents] == sizes
    assert sorted(t for r in result.intents for t in r.targets) == sorted(intent.targets)
    assert set(result.module_ids) == set(modules)
    assert all(r.rate_rpm == 500 and r.duration_seconds == 10 for r in result.intents)
    assert [op.description['module_id'] for op in result.operations('parent',())] == list(result.module_ids)


def test_incompatible_modules_and_collateral_wells_are_not_silently_used():
    router, modules, layout, intent = pool_fixture(4,'AB')
    modules['hhs0']['rate_range_rpm'] = [600,1000]
    modules['hhs1']['labware'] = ['A']
    planner = ProcessingPoolPlanner()
    result = planner.plan(intent,layout,SimpleNamespace(processing_modules=lambda _:modules),router)
    assert result.module_ids == ('hhs1','hhs2')
    extra = SimpleNamespace(reference='hidden',labware='A',well='A2')
    with pytest.raises(ValueError,match='COLLATERAL_EXPOSURE'):
        planner.plan(intent,replace_layout(layout,extra),SimpleNamespace(processing_modules=lambda _:modules),router)
    for cap in modules.values(): cap['labware'] = ['A']
    with pytest.raises(ValueError,match='POOL_NO_ROUTE: B'):
        planner.plan(intent,layout,SimpleNamespace(processing_modules=lambda _:modules),router)


def replace_layout(layout,extra):
    return SimpleNamespace(bindings=(*layout.bindings,extra))


def test_constrained_assignment_and_invalid_module_identity():
    planner=ProcessingPoolPlanner()
    modules={'one':{'plates_per_round':1},'two':{'plates_per_round':1}}
    assert planner.assign({'a':['one','two'],'b':['one']},modules)=={'b':'one','a':'two'}
    with pytest.raises(ValueError,match='MODULES_INVALID'):
        DeviceRounds(('a','b'),module_ids=('one',)).selected_modules()
    assert DeviceRounds(('a','b'),module_id='one').selected_modules()==('one','one')
    assert DeviceRounds(('a','b'),module_ids=('one','two')).selected_modules()==('one','two')


class FourShakers(ShakerFixture):
    operation='orbital_shake'
    def build(self, context):
        port, device, slots, limits, mapper = super().build(context)
        modules={f'hhs{i}':{'labware':list('ABCD'),'plates_per_round':1} for i in range(4)}
        return port,replace(device,processing_capabilities={'orbital_shake':modules}),slots,limits,mapper


@pytest.mark.integration
def test_culs_four_plate_program_keeps_selected_device_for_each_child(tmp_path):
    names='abcd'
    source='\n'.join(['let water=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):1000uL]);',
        *(f'let p{n}=plate(format=PlateFormat.WELL_96,capacity=2200uL); let {n}=p{n}[A1];' for n in names),
        *(f'{n} << [water:200uL];' for n in names),
        'let samples=group([a[0],b[0],c[0],d[0]]);',
        'agit(sample=samples,mode=shake,motion=orbital,rate=500rpm,duration=10s);'])
    fixture=FourShakers()
    plan,_,app=fixture.open(tmp_path,source)
    try:
        result=app.execute(plan,init_state(plan))
        assert result.ok,result.diagnostics
        method,=[m for m,_ in fixture.port.executions]
        steps=[op for op in method.operations if getattr(op.intent,'capability',None)=='orbital_shake']
        assert [op.description['module_id'] for op in steps]==['hhs0','hhs1','hhs2','hhs3']
        assert len({op.intent.targets[0] for op in steps})==4
    finally: app.close()


@pytest.mark.integration
@pytest.mark.parametrize('operation,lost', [('shake',False), ('heat',False), ('shake',True)])
def test_flex_pool_dispatches_to_real_module_id_and_stops_on_unknown(tmp_path, monkeypatch, operation, lost):
    from tests.support.workspace_manager.labware_motion import MotionFixture
    source = ('let pa=plate(format="96well",capacity=200uL); let a=pa[A1];'
              'let pb=plate(format="96well",capacity=200uL); let b=pb[A1];'
              'let pc=plate(format="96well",capacity=200uL); let c=pc[A1];'
              'let stock=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):200uL]);'
              'a[0] << [stock:50uL]; b[0] << [stock:50uL]; c[0] << [stock:50uL];'
              'let samples=group([a[0],b[0],c[0]]);')
    source += ('with env(thermal=37C,duration=1s){hold(sample=samples);}' if operation == 'heat' else
               'agit(sample=samples,mode=shake,motion=orbital,rate=500rpm,duration=1s);')

    def configure(raw):
        raw['labware_moves'] = {}
        raw['labware']['stock']['slot'] = 'B1'
        raw['labware']['second'] = {**raw['labware']['assay'], 'slot': 'D2'}
        raw['labware']['third'] = {**raw['labware']['assay'], 'slot': 'C2'}
        plates = [addr for addr in raw['bindings'].values() if addr['labware'] == 'assay']
        plates[1]['labware'] = 'second'
        plates[2]['labware'] = 'third'
        raw['modules'] = {name: {'model': 'heaterShakerModuleV1', 'slot': slot,
                                'adapter': 'opentrons_96_flat_bottom_adapter'}
                          for name,slot in [('first','C1'),('second','C3')]}

    plan, _, app = MotionFixture().build(tmp_path, configure, source)
    calls=[]
    try:
        backend = app.host.gateway.port.session.backend
        for name, module in backend.modules.items():
            method = 'set_target_temperature' if operation == 'heat' else 'set_and_wait_for_shake_speed'
            original = getattr(module, method)
            def invoke(value=None, original=original, name=name, **kwargs):
                value = value if value is not None else kwargs["celsius"]
                calls.append((name,value))
                if lost and name == 'second':
                    raise RuntimeError('Injected unknown result on second module')
                return original(value)
            monkeypatch.setattr(module,method,invoke)
        result=app.execute(plan,init_state(plan))
        assert result.ok == (not lost), (result.diagnostics,result.user_result)
        order = ['first','second'] if lost else ['first','second','first']
        assert calls == [(name,37 if operation == 'heat' else 500) for name in order]
        revision, positions = app.client.lifecycle.operations.motions.motion.positions()
        assert positions['assay']==('module:first' if lost else 'D1')
        assert positions['second']==('module:second' if lost else 'D2')
        assert positions['third']=='C2'
        assert revision == (2 if lost else 6)
        if not lost:
            assert sum('Delaying' in command for command in backend.protocol.commands()) == 2
        if lost:
            assert app.client.run_until_settled(result.user_result['os']['run_id']).status == 'needs_reconciliation'
    finally:
        app.close()


def test_pool_subset_keeps_volume_identity_and_rejects_mismatched_metadata():
    from culsma_os.device_manager.instruments.execution_models import ThermalHoldIntent, ProcessingMaterialVolume
    planner=ProcessingPoolPlanner()
    volumes=tuple(ProcessingMaterialVolume(p,10+i) for i,p in enumerate('abc'))
    intent=ThermalHoldIntent('hold',tuple('abc'),37,10,material_volumes=volumes)
    child=planner.subset(intent,[0,2],'second')
    assert child.targets==('a','c') and child.material_volumes==(volumes[0],volumes[2])
    assert child.step_id=='second' and child.duration_seconds==10
    with pytest.raises(ValueError,match='VOLUME_TARGET_MISMATCH'):
        planner.subset(replace(intent,material_volumes=volumes[:1]),[0])


def test_pool_location_uses_projected_positions_and_validated_routes():
    from unittest.mock import Mock
    planner=ProcessingPoolPlanner()
    placement=Mock()
    placement.positions.return_value=(1,{'A':'D1'})
    layout=SimpleNamespace(bindings=())
    cap={'plates_per_round':1,'round_exchange':'os_dock'}
    planner.validate_location(placement,layout,'A','one',cap,{'A':'module:one'})
    placement.require_module.assert_called_once_with('A','one',{'A':'module:one'})
    placement.round_routes.assert_not_called()
    planner.validate_location(placement,layout,'A','one',cap,None)
    placement.round_routes.assert_called_once_with((),['A'],'one',{'A':'D1'})
    with pytest.raises(ValueError,match='DOCK_CAPACITY_INVALID'):
        planner.validate_location(placement,layout,'A','one',{**cap,'plates_per_round':2},None)
    with pytest.raises(ValueError,match='ROUND_MOTION_UNAVAILABLE'):
        planner.validate_location(None,layout,'A','one',cap,None)


def test_pool_preserves_single_device_and_retained_operation_paths():
    planner=ProcessingPoolPlanner()
    router,modules,layout,intent=pool_fixture(1)
    device=SimpleNamespace(processing_modules=lambda _:modules)
    assert planner.plan(intent,layout,device,router) is None
    assert planner.plan(SimpleNamespace(capability='magnetic_separation'),None,None,None) is None
    router,modules,layout,intent=pool_fixture(2,'A')
    for cap in modules.values(): cap['rate_range_rpm']=[600,1000]
    with pytest.raises(ValueError,match='POOL_NO_ROUTE.*AGITATION_RATE_UNSUPPORTED'):
        planner.plan(intent,layout,SimpleNamespace(processing_modules=lambda _:modules),router)


@pytest.mark.parametrize('mode,cap,error', [
    ('batch',{'plates_per_round':1},None),
    ('stepwise',{'plates_per_round':1},'REQUIRE_BATCH_EXECUTION'),
    ('stepwise',{'holders_per_round':1},None),
    ('stepwise',{'plates_per_round':1,'round_exchange':'os_dock'},None),
    ('batch',{'plates_per_round':1,'round_exchange':'os_dock'},'REQUIRE_STEPWISE_EXECUTION'),
])
def test_round_execution_matches_the_advertised_driver_path(mode,cap,error):
    from culsma_os.program_manager.interactors.processing_preparation import ProcessingPreparationInteractor
    owner=ProcessingPreparationInteractor(None,None,SimpleNamespace(preferred_execution_mode=mode),None,devices=None)
    if error:
        with pytest.raises(ValueError,match=error):
            owner.require_round_execution([cap],None)
    else:
        owner.require_round_execution([cap],None)
    owner.gateway=None
    device=SimpleNamespace(feedback_capabilities=SimpleNamespace(completion_units=(mode,)))
    if error:
        with pytest.raises(ValueError,match=error):
            owner.require_round_execution([cap],device)
    else:
        owner.require_round_execution([cap],device)


def test_docked_wave_partition_uses_capability_and_effect_conditions():
    from culsma_os.scheduler.rounds.docked import DockedProcessingRounds
    intents=tuple(OrbitalShakeIntent(f's{i}',(str(i),),500,15) for i in range(5))
    caps={'one':{'parallel_processing':True},'two':{'parallel_processing':True}}
    modules=('one','two','one','two','one')
    assert DockedProcessingRounds.waves(intents,modules,tuple('ABCDE'),caps)==((0,1),(2,3),(4,))
    changed=(*intents[:1],replace(intents[1],duration_seconds=10),*intents[2:])
    assert DockedProcessingRounds.waves(changed,modules,tuple('ABCDE'),caps)==((0,),(1,),(2,3),(4,))
    assert DockedProcessingRounds.waves(intents,modules,tuple('AACDE'),caps)==((0,),(1,2),(3,4))
    caps['two']={}
    assert DockedProcessingRounds.waves(intents,modules,tuple('ABCDE'),caps)==tuple((i,) for i in range(5))


def test_docked_dispatch_checks_cancellation_before_commands():
    from unittest.mock import Mock
    from culsma_os.scheduler.rounds.docked import DockedProcessingRounds
    owner=SimpleNamespace(context=SimpleNamespace(run_id='r'),layout=SimpleNamespace(revision=3))
    scheduler=Mock();scheduler.evidence.cancellation_requested.return_value=False
    DockedProcessingRounds.check_dispatch(owner,scheduler,'permit')
    scheduler.resource.validate_active_permit.assert_called_once_with('permit')
    scheduler.space.validate_snapshot.assert_called_once_with('r',3)
    scheduler.evidence.cancellation_requested.return_value=True
    with pytest.raises(ValueError,match='PROCESSING_ROUNDS_CANCELLED'):
        DockedProcessingRounds.check_dispatch(owner,scheduler,'permit')
    scheduler.gateway.prepare_processing.assert_not_called()
