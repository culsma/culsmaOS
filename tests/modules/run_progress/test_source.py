from types import SimpleNamespace

from culsma_os.run_progress.source import RunProgressSource


def test_capture_program_statements_reads_the_declared_source_span(tmp_path):
    from culsma.common.source import Span
    from culsma.pipeline.plan_nodes import PlanStep, ProtocolPlan, PlanProgram
    statement = 'd << [s:20uL];'
    path = tmp_path / 'input.culs'
    path.write_text(statement + '\nreturn d;')
    step = PlanStep('transfer', 'Mutation', span=Span(1, 1, 0, len(statement) - 1))
    program = PlanProgram([ProtocolPlan(protocol_id='p', protocol_name='entry', steps=[step])])
    frontend = SimpleNamespace(prepared_program=SimpleNamespace(protocols=[]), entry_sources=[path])
    assert RunProgressSource.capture_program_statements(frontend, program) == {
        'transfer': {'statement': statement, 'line': 1, 'file': 'input.culs'}}
    assert RunProgressSource.collect_program_steps(program) == [('entry', step)]


def test_program_step_uses_actual_saved_plan_and_does_not_guess_unknown_steps():
    from culsma.common.source import Span
    from culsma.pipeline.plan_nodes import PlanStep, ProtocolPlan, PlanProgram
    program = PlanProgram([ProtocolPlan('p', 'Water route', steps=[
        PlanStep('spin', 'agit', span=Span(14, 1, 0, 3))])])
    value = RunProgressSource.resolve_active_statements({'current_steps': [
        {'step_id': 'spin/round/1'}, {'step_id': 'not-in-plan'}]}, program)
    assert value['program_steps'] == [{'step_id': 'spin', 'protocol': 'Water route', 'operation': 'agit', 'line': 14}]
    assert RunProgressSource.resolve_active_statements(None, program) is None



def test_compiled_source_is_frozen_and_read_after_checkpoint_restore(tmp_path):
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_os.program_manager.interactors.semantics import HostedRuntimeInteractor
    from culsma_os.program_manager.interactors.execution import ExecutionHostInteractor
    source = tmp_path / 'test.culs'
    source.write_text('let s=tube(label="Source",capacity=2000uL,load=[content(kind=formulation,type=buffer,code="PBS"):100uL]);\n'
                      'let d=tube(label="Destination",capacity=2000uL);\nd << [s:20uL];\nreturn d;')
    compiled = CompilationInteractor().compile([source])
    host = HostedRuntimeInteractor()
    checkpoint = host.create(compiled.plan, compiled.state, 'r')
    source.write_text('changed live file')
    execution = ExecutionHostInteractor(SimpleNamespace(get=lambda run: SimpleNamespace(checkpoint=checkpoint)), host, None)
    plan, statements = execution.progress_source('r')
    step = next(s for _, s in RunProgressSource.collect_program_steps(plan) if s.op == 'Mutation' and s.span.line == 3)
    attached = RunProgressSource.resolve_active_statements({'current_steps': [{'step_id': step.step_id}]}, plan, statements)
    assert attached['program_steps'][0]['statement'] == 'd << [s:20uL];'
    assert attached['program_steps'][0]['line'] == 3



def test_repeat_templates_map_to_their_own_source():
    from culsma.common.source import Span
    from culsma.pipeline.plan_nodes import PlanStep, PlanProgram, ProtocolPlan
    child = PlanStep('template', 'Mutation', span=Span(4, 1, 0, 5))
    program = PlanProgram([ProtocolPlan('p', 'p', steps=[PlanStep('repeat', 'runtime_repeat', args={'body_steps': [child]})])])
    attached = RunProgressSource.resolve_active_statements({'current_steps': [{'step_id': 'repeat.i2.template/round/1'}]},
        program, {'template': {'statement': 'd << [s:20uL];'}})
    assert attached['program_steps'][0]['statement'] == 'd << [s:20uL];'
    assert RunProgressSource.resolve_source_step_id('unknown.template', {'template'}) is None



def test_nested_repeat_prefers_the_innermost_executing_statement():
    steps = {'outer', 'inner', 'transfer'}
    assert RunProgressSource.resolve_source_step_id('outer.i0.inner.i1.transfer/round/1', steps) == 'transfer'
