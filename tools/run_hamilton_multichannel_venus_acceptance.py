"""Run packaged CULS -> OS -> Hamilton cases in isolated VENUS simulation.

Place this runner, base.json (a station configuration) and the three current
CULS/OS/Hamilton wheels together. Run with the installed Windows Python.
Product files, station state and physical consumables are not updated.
"""
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import json
import os
import sys
import traceback
import zipfile


def write_json(path, value):
    path.write_text(json.dumps(report_json(value), indent=2, default=str), encoding='utf-8')


def report_json(value):
    """Render report-only material ledger keys without modifying runtime state."""
    if isinstance(value, dict):
        return {str(k): report_json(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [report_json(v) for v in value]
    return value


def load_acceptance_wheels(root):
    overlay = root / 'wheel'
    overlay.mkdir(exist_ok=False)
    wheels = sorted(root.glob('*.whl'))
    assert len(wheels) == 3, 'Expected current CULS, OS and Hamilton wheels'
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(overlay)
    sys.path.insert(0, str(overlay))
    import culsma
    import culsma_os
    import culsma_driver_hamilton
    for module in (culsma, culsma_os, culsma_driver_hamilton):
        assert Path(module.__file__).is_relative_to(overlay), module.__file__
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in wheels}


def acceptance_case(base, name):
    config = deepcopy(base)
    config.update(mode='simulation', execution_selection={'mode':'simulation','simulator':'venus'},
                  execution_strategy='batch', device_id='multichannel-acceptance-' + name)
    config['processing'] = {'magnet': config['processing']['magnet']}
    config['processing']['magnet']['execution'] = 'venus_simulation'
    channels = [2,4,6] if name == 'sparse' else list(range(1,9))
    config['execution']['channel'].update(installed_indices=list(range(1,9)), available_indices=channels, index=channels[0])
    config['execution']['tips']['available_positions'] = [str(i) for i in range(1,97)]
    config['bindings'] = {'entry.s0::alloc': {'labware':'WATER_T36_SITE4','well':'1'}}
    for row in 'ABCDEFGH':
        for col in (1,2):
            well = f'{row}{col}'
            config['bindings'][f'entry.s1::well::{well}::alloc'] = {'labware':'DWP96_E4','well':well}
    source = '''let stock=tube(capacity=60mL,load=[content(kind=ContentKind.FORMULATION,type=ContentType.BUFFER,code="PBS"):10mL]);
let assay=plate(format="96well",capacity=2000uL);
'''
    wells = ['A1','C1','E1'] if name == 'sparse' else [f'{r}1' for r in 'ABCDEFGH']
    for well in wells:
        source += f'assay[{well}] << [stock:100uL];\n'
    if name == 'magnetic':
        source += '''let samples=assay[A1:H1];
with env(field=magnetic_rack) {
hold(samples);
sep(sample=samples,program=magnetic_program(duration=1s),component_fates={PBS:{bound:0%,flowthrough:100%}});
let outputs=assay[A2:H2];
'''
        source += '\n'.join(f'outputs[{i}] << [samples[{i}].contents[1]:10uL];' for i in range(8)) + '\n}\n'
    elif name == 'sparse':
        source += '\n'.join(f'let source_{r}=assay[{r}1]; assay[{r}2] << [source_{r}[0]:10uL];' for r in 'ACE')
    else:
        source += 'let wells=assay[A1:H1];\nrepeat 2 {\n'
        source += '\n'.join(f'wells[{i}] << [wells[{i}]:10uL];' for i in range(8)) + '\n}\n'
        source += 'assay[A2] << [' + ','.join(f'wells[{i}]:10uL' for i in range(8)) + '];\n'
    return config, source


def read_venus_route(station):
    agent = json.loads((station / 'agent/agent.json').read_text(encoding='utf-8-sig'))
    if agent.get('venus'):
        return agent['venus']
    routes = {(m['venus_port'], m['trace_directory']) for m in agent['methods'] if m.get('venus_port')}
    assert len(routes) == 1, 'Expected one installed VENUS route'
    port, directory = routes.pop()
    return {'port':port, 'trace_directory':directory}


def run_case(root, base, name, route):
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.driver_framework.execution_mode import ExecutionMode, ExecutionSelection
    from culsma_os.program_manager.models import HostBuildContext, RunRequest
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    work = root / name
    work.mkdir(exist_ok=False)
    venus = work / 'venus'
    os.environ['CULSMA_HAMILTON_VENUS_WORKSPACE'] = str(venus)
    config, text = acceptance_case(base, name)
    config['venus'] = route
    cfg, source = work / 'device.json', work / 'case.culs'
    write_json(cfg, config)
    source.write_text(text, encoding='utf-8')
    selection = ExecutionSelection(ExecutionMode.SIMULATION, 'venus')
    assert config['execution_selection'] == selection.as_record()
    compiled = CompilationInteractor().compile([source])
    from culsma.pipeline.plan_nodes import PlanStepTree
    from culsma.runtime.material.args import arg_string
    fixed = {'entry.s0::alloc': {'labware':'WATER_T36_SITE4','well':'1'}}
    for plan in compiled.plan.plans:
        for step in PlanStepTree.leaves(plan.steps):
            if step.op == 'AllocContainer' and arg_string(step.args.get('carrier_kind')) == 'plate':
                fixed[step.step_id] = {'labware':'DWP96_E4', 'well':arg_string(step.args.get('carrier_position'))}
    app = OSApplicationFactory({'hamilton-venus':HamiltonOSDeviceFactory()}).build(
        HostBuildContext(work/'os.sqlite3', 'hamilton-venus', cfg, work/'artifacts',
                         station_id='multichannel-venus-sim', station_root=work/'station', execution_selection=selection))
    result = {'case':name, 'source_sha256':sha256(source.read_bytes()).hexdigest(), 'mode':'simulation'}
    try:
        app.client.start()
        run = app.client.submit_run(RunRequest(compiled.plan, compiled.state, setup_preferences={'fixed':fixed}))
        result['run_id'] = run
        write_json(work/'result.json', {**result, 'state':'preparing'})
        record = app.client.get_run(run)
        write_json(work/'preparation-report.json', asdict(app.client.result(run)))
        assert record.status == 'awaiting_setup' and record.error is None, (record.status, record.error, app.client.result(run))
        plan = app.client.setup_plan(run)
        app.client.begin_setup(run, plan['fingerprint'])
        app.client.confirm_setup(run, plan['fingerprint'], True, 'simulation_fixture')
        write_json(work/'result.json', {**result, 'state':'running'})
        app.client.run_until_settled(run)
        record = app.client.get_run(run)
        result.update(status=record.status, error=record.error, body_error=record.body_error)
        write_json(work/'os-report.json', asdict(app.client.result(run)))
    finally:
        app.close()
    return collect_case_result(work, name, result)


def collect_case_result(work, name, result):
    """Verify already captured receipts without starting or repeating a method."""
    venus = work / 'venus'
    receipts, traces, methods = [], [], []
    for log in sorted(venus.glob('jobs/executions/*/process.log')):
        receipt = json.loads(log.read_text())
        trace = log.with_name('vendor-trace.trc')
        valid = (receipt.get('simulation_requested') is True and receipt.get('physical_execution') is False
                 and receipt.get('start_requests') == 1 and receipt.get('vendor_cleanup_completed') is True
                 and receipt.get('outcome') == 'completed' and receipt.get('final_run_state') == 0
                 and trace.is_file() and sha256(trace.read_bytes()).hexdigest() == receipt.get('trace_sha256'))
        receipts.append({'valid':valid, **receipt})
        if trace.is_file():
            trace_text = trace.read_text(encoding='cp1252', errors='replace')
            trace.with_suffix('.txt').write_text(trace_text, encoding='utf-8')
            traces.extend(trace_text.splitlines())
        for method in log.parent.glob('execution/*generated.hsl'):
            methods.extend(method.read_text().splitlines())
    result['receipts'] = receipts
    result['channel_calls'] = [s.strip() for s in methods if 'stepResults = CulsmaPipetting::Channel_' in s]
    result['mounted_trace'] = [s.strip() for s in traces if 'MOUNTED_TRAVERSE' in s]
    write_json(work/'result.json', result)
    assert result['status'] == 'completed', result
    assert receipts and all(r['valid'] for r in receipts), receipts
    expected_mask = '01010100' if name == 'sparse' else '11111111'
    assert any('"'+expected_mask+'"' in s for s in result['channel_calls']), result['channel_calls']
    if name == 'magnetic':
        assert any('A1PMDNtm1 1 1 1 1 1 1 1&' in s for s in result['mounted_trace']), result['mounted_trace']
        assert any('A1PMDU' in s for s in result['mounted_trace']), result['mounted_trace']
    result['state'] = 'passed'
    write_json(work/'result.json', result)
    return {k:v for k,v in result.items() if k not in ('receipts','channel_calls','mounted_trace')}


def main(root):
    report = {'state':'starting', 'physical_execution':False, 'cases':[]}
    try:
        report['wheels'] = load_acceptance_wheels(root)
        write_json(root/'result.json', report)
        for key in ('CULSMA_HAMILTON_VENUS_LEGACY_CONFIG','CULSMA_HAMILTON_LABWARE_ROOT','CULSMA_HAMILTON_PRIVATE_LABWARE'):
            os.environ.pop(key, None)
        base = json.loads((root/'base.json').read_text())
        station = Path(os.environ['LOCALAPPDATA'])/'CulsmaOS/windows-preview'
        route = read_venus_route(station)
        for name in ('magnetic','sparse','mix_pool'):
            report['current_case'] = name
            write_json(root/'result.json', report)
            report['cases'].append(run_case(root, base, name, route))
            write_json(root/'result.json', report)
        report['state'] = 'passed'
    except Exception:
        report.update(state='failed', exception=traceback.format_exc())
    write_json(root/'result.json', report)
    print(json.dumps(report, indent=2))
    return 0 if report['state'] == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main(Path(__file__).resolve().parent))
