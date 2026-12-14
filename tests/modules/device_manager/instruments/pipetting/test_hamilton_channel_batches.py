"""OS owns identity/dependency planning; external Hamilton owns native lowering."""
from types import SimpleNamespace
import pytest
from culsma_os.device_manager.instruments.pipetting.batching.planning import PipettingBatchPlanning
from culsma_os.program_manager.placement.position_allocation import PhysicalLayoutMapping


def transfer(identity, source, target):
    return SimpleNamespace(step_id=identity, target=SimpleNamespace(container_id=target),
                           aliquots=(SimpleNamespace(source=SimpleNamespace(container_id=source)),))


def test_dependencies_split_but_shared_sources_and_pooling_do_not():
    planner = PipettingBatchPlanning()
    intents = [transfer('a','s','a'), transfer('b','s','b'), transfer('c','a','c')]
    result=planner.plan_group(intents,range(1,9))
    assert [[m.step_id for m in b.members] for b in result.batches]==[['a','b'],['c']]
    pooling=[transfer(str(i),str(i),'pool') for i in range(10)]
    assert [len(b.members) for b in planner.plan_group(pooling,range(1,9)).batches]==[8,2]


def test_logical_positions_can_remap_but_fixed_loads_remain_fixed():
    demands=[{'allocation_id':str(i),'well':well} for i,well in enumerate(('A1','B2','C3'))]
    positions=[{'labware':'plate','well':well} for well in ('A1','A2','B1','B2','C1','C2')]
    mapping=PhysicalLayoutMapping()
    result=mapping.allocate_sequence_to_columns(demands,positions,lambda d,p:True)
    assert [p['well'] for p in result]==['A1','B1','C1']
    result=mapping.allocate_sequence_to_columns(demands,positions,lambda d,p:True,
        fixed={'1':{'labware':'plate','well':'B2'}})
    assert result[1]['well']=='B2'
    assert len({p['well'] for p in result})==3


@pytest.mark.integration
@pytest.mark.parametrize('strategy',['stepwise','batch'])
@pytest.mark.parametrize('scenario',['transfer','magnetic','pool','mix','head96','head96_staging'])
def test_normal_culs_group_reaches_hamilton_local_model(tmp_path,strategy,scenario):
    magnetic=scenario=='magnetic'
    import json
    from tests.support.paths import HAMILTON_TRANSFER
    from tests.support.integration.hamilton import HamiltonSetupFixture
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.program_manager.models import HostBuildContext
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory, HamiltonLocalSimulationBackendFactory
    original=json.loads((HAMILTON_TRANSFER/'setup.json').read_text())
    execution=original['execution']
    execution['channel'].update(installed_indices=list(range(1,9)),available_indices=list(range(1,9)))
    execution['tips']['available_positions']=[str(i) for i in range(1,97)]
    config={'schema':'culsma_hamilton_device_v1','device_id':'eight-channels','mode':'simulation',
        'execution_strategy':strategy,'layout':original['layout'],'execution':execution,'bindings':{'entry.s0::alloc':{'labware':'source_vessel','well':'1'}},'well_positions':{'destination_plate':{f'{row}{col}':str((col-1)*8+i+1) for col in range(1,13) for i,row in enumerate('ABCDEFGH')}},'agent':{}}
    source=tmp_path/'columns.culs'
    source.write_text('''let stock = tube(capacity=2000uL,load=[content(kind=ContentKind.FORMULATION,type=ContentType.BUFFER,code="PBS"):1000uL]);
let assay = plate(format="96well",carrier_id="Assay",capacity=2000uL);
assay[A1:H1] << [series(stock,[20uL,30uL,40uL,50uL,60uL,70uL,80uL,90uL])];''')
    if magnetic:
        config['processing']={'magnet':{'module_id':'magnet','kind':'passive_rack','execution':'local_model_only','labware':['destination_plate']}}
        source.write_text(source.read_text()+"""
let samples=assay[A1:H1];
with env(field=magnetic_rack) {
  hold(samples);
  sep(sample=samples,program=magnetic_program(duration=5min),component_fates={PBS:{bound:0%,flowthrough:100%}});
  let outputs=assay[A2:H2];
"""+ '\n'.join(f'outputs[{i}] << [samples[{i}].contents[1]:10uL];' for i in range(8))+'\n}')
    if scenario=='pool':
        source.write_text(source.read_text()+'\nlet wells=assay[A1:H1]; let pool=assay[A2]; pool[0] << ['+
            ','.join(f'wells[{i}]:10uL' for i in range(8))+'];')
    if scenario=='mix':
        source.write_text(source.read_text()+'\nlet wells=assay[A1:H1]; repeat 5 {\n'+ '\n'.join(
            f'wells[{i}] << [wells[{i}]:10uL];' for i in range(8))+'\n}')
    if scenario in ('head96', 'head96_staging'):
        # The first rack fills the plate. A separate staged support contains two columns.
        config['layout']['labware']['staged_tips'] = {**config['layout']['labware']['tips'], 'site':'2'}
        execution['tips']['available_positions'] = [str(i) for i in range(1,17)] + [f'staged_tips/{i}' for i in range(1,17)]
        tip_model = config['layout']['labware']['tips']['model']
        execution['channel']['head96'] = {'tip_models':{tip_model:{
            'volume_range_uL':[10,300], 'liquid_classes':{execution['liquid_class']:'Water_96'},
            'prepared_tip_supports':{'staged_tips':[str(i) for i in range(1,17)]}}}}
        if scenario == 'head96_staging':
            execution['tips']['available_positions'] = [str(i) for i in range(1,33)]
            policy = execution['channel']['head96']['tip_models'][tip_model]
            policy.update(prepared_tip_supports={'staged_tips': []}, staging_supports=['staged_tips'])
            execution['channel']['head96']['timing'] = {
                'profile_id':'test-assumed-seconds', 'head_change_seconds':2,
                'call_seconds':{
                    'channels':{'tip_pickup':1,'tip_return':1,'tip_eject':1,'aspirate':100,'dispense':100},
                    'head96':{'tip_pickup':2,'tip_eject':2,'aspirate':1,'dispense':1}}}
        source.write_text(source.read_text().split('assay[A1:H1]')[0] + 'assay[A1:H2] << [stock:30uL];\n'
            + 'let samples=assay[A1:H2]; let outputs=assay[A3:H4];\n'
            + '\n'.join(f'outputs[{i}] << [samples[{i}]:20uL];' for i in range(16)))
    config_path=tmp_path/'deck.json' ;config_path.write_text(json.dumps(config))
    template={'schema':'culsma_hamilton_local_loadout_v1','profile':{
        'profile_id':'test','channel_index':1,'min_volume_uL':'10','max_volume_uL':'300',
        'volume_resolution_uL':'0.1','tip_capacity_uL':'300',
        'liquid_classes':[execution['liquid_class']],'aspiration_heights_mm':['2.5'],'dispense_heights_mm':['5']},
        'state':{'vessels':{'source':{'capacity_uL':'60000','volume_uL':'0'}},
        'aliases':{'source_vessel/1':'source'},'available_tips':['tips/1'],'waste_positions':['culsma_waste/1']}}
    loadout=tmp_path/'loadout.json';loadout.write_text(json.dumps(template))
    factory=HamiltonOSDeviceFactory(backend_factory=HamiltonLocalSimulationBackendFactory(loadout,tmp_path/'model',independent_runs=True,magnetic_loadout_path=loadout))
    app=OSApplicationFactory(session_factories={'hamilton-agent':factory}).build(
        HostBuildContext(tmp_path/'os.sqlite3','hamilton-agent',config_path,tmp_path/'artifacts'))
    try:
        compiled=CompilationInteractor().compile([source])
        assert not [d for d in [*compiled.semantic.diagnostics,*compiled.typed.diagnostics,*compiled.plan.diagnostics] if d.severity=='error'], [d.to_dict() for d in [*compiled.semantic.diagnostics,*compiled.typed.diagnostics,*compiled.plan.diagnostics]]
        from culsma_os.program_manager.interactors.semantics import HostedRuntimeInteractor
        assert not HostedRuntimeInteractor().validate_plan(compiled.plan),[d.to_dict() for d in HostedRuntimeInteractor().validate_plan(compiled.plan)]
        from culsma_os.program_manager.models import RunRequest
        app.client.start()
        run_id=app.client.submit_run(RunRequest(compiled.plan,compiled.state))
        run=app.client.get_run(run_id)
        assert run.error is None, (run.error, [d.get('message') for d in (app.client.execution.host.codec.loads(run.checkpoint).get('preflight') or {}).get('diagnostics',[])])
        assert run.status=='awaiting_setup', (run.status,app.client.result(run_id))
        plan=app.client.setup_plan(run_id)
        app.client.begin_setup(run_id,plan['fingerprint'])
        app.client.confirm_setup(run_id,plan['fingerprint'],acknowledged=True,source='simulation_fixture')
        app.client.run_until_settled(run_id)
        result=app.client.result(run_id)
        assert result.ok,[d.to_dict() for d in result.diagnostics]
        state=app.host.gateway.port.backend.snapshot()
        events=[e for a in state['attempts'].values() for e in a['events']]
        if scenario in ('head96', 'head96_staging'):
            aspirates = [e for e in events if e['kind']=='aspirate']
            assert len(aspirates) == 32
            assert len(state['state']['used_tips']) == 32
            # Explicit, separate scalar statements are independent only in a batch run.
            if strategy == 'batch':
                assert [e['function'] for e in aspirates].count('Head96Aspirate') == 16
                assert len({e['line'] for e in aspirates if e['function']=='Head96Aspirate'}) == 1
                if scenario == 'head96_staging':
                    assert len([e for e in events if e['kind']=='tip_eject' and e['location'].startswith('staged_tips/')]) == 16
                    assert sum(a['consumed_tips'] for a in state['attempts'].values()) == 32
            return
        if magnetic:
            assert float(state['state']['virtual_time_seconds'])==300
            assert len([e for e in events if e['kind']=='magnetic_wait'])==1
        elif scenario=='transfer':
            assert len({e['line'] for e in events if e['kind']=='dispense'})==1
        assert {e['channel'] for e in events if e['kind']=='aspirate'}==set(range(1,9))
        tips=48 if scenario=='mix' and strategy=='stepwise' else (16 if scenario!='transfer' else 8)
        assert len(state['state']['used_tips'])==tips
        if scenario=='pool':
            assert len([e for e in events if e['kind']=='aspirate'])==16
    finally:
        app.close()


def test_head_selection_windows_span_channel_batches_but_stop_at_processing_and_dependencies():
    planner = PipettingBatchPlanning()
    a = [transfer(str(i),'source'+str(i),'target'+str(i)) for i in range(32)]
    b = [transfer('b'+str(i),'target'+str(i),'out'+str(i)) for i in range(16)]
    ops = [SimpleNamespace(intent=i) for i in [*a,*b,object(),*[
        transfer('z'+str(i),'final'+str(i),'end'+str(i)) for i in range(2)]]]
    result = planner.plan_operations(ops,range(1,9),select_head=True)
    assert [len(g) for g in result.as_dict()['independent_steps']] == [32,16,2]
    assert [len(b.members) for b in result.batches] == [8,8,8,8,8,8,2]
    assert 'independent_steps' not in planner.plan_group(a,range(1,9)).as_dict()
