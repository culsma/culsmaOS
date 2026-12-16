import pytest

from culsma_os.run_progress.presentation import RunProgressPresentation


@pytest.mark.parametrize('status,saved,label,busy', [
    ('waiting', {'state': 'dispatched'}, 'Waiting for device', True),
    ('running', {'state': 'attention'}, 'Device error', False),
    ('running', {'state': 'interrupted'}, 'Interrupted', False),
    ('running', {'state': 'returned', 'outcome': 'unknown'}, 'Review required', False),
    ('completed', {'state': 'observed'}, 'Experiment completed', False),
])
def test_execution_status_distinguishes_observation_from_run_completion(status, saved, label, busy):
    result = RunProgressPresentation().describe_execution_status(status, saved, 'Incubate')
    assert result['status_label'] == label and result['busy'] is busy
    assert result['title'] == ('Experiment completed' if status == 'completed' else 'Incubate')


def test_device_step_description_retains_ordinal_and_driver_detail():
    presentation = RunProgressPresentation()
    assert presentation.describe_device_step({'kind': 'transfer', 'ordinal': 2, 'detail': 'A1 to A2'}, 4) == (
        '2/4 · Transfer liquid · A1 to A2')
    assert presentation.describe_device_step({}) == 'Device operation'


@pytest.mark.parametrize('status,title,busy', [('waiting', '2/6 · Incubate', True),
    ('completed', 'Experiment completed', False), ('needs_reconciliation', 'Review required', False),
    ('cancel_requested', 'Cancellation requested', False), ('paused', 'Experiment paused', False)])
def test_run_state_overrides_last_device_observation(status, title, busy):
    saved = {'run_id': 'r', 'state': 'observed', 'step_count': 6, 'observed_at': 'unchanged',
             'current_steps': [{'step_id': 's2', 'ordinal': 2, 'kind': 'thermal_hold'}],
             'last_completed_step': {'ordinal': 1, 'kind': 'transfer'}}
    result = RunProgressPresentation().build_progress_view({'run_id': 'r', 'status': status,
                                              'execution_evidence': {'progress': saved}})
    assert result['title'] == title and result['busy'] == busy
    assert result['last_completed_step'] == '1/6 · Transfer liquid'
    assert result['observed_at'] == 'unchanged'
    assert RunProgressPresentation().build_progress_view({'run_id': 'another', 'execution_evidence': {'progress': saved}}) is None



def test_no_report_does_not_claim_hardware_started():
    result = RunProgressPresentation().build_progress_view({'run_id': 'r', 'status': 'waiting',
        'execution_evidence': {'progress': {'run_id': 'r', 'state': 'dispatched', 'operation_kind': 'centrifuge'}}})
    assert result['title'] == 'Centrifuge' and result['message'] == 'Waiting for device feedback.'



def test_counts_use_completions_not_highest_active_ordinal():
    result = RunProgressPresentation.summarize_completed_steps({'step_count': 12, 'completed_count': 3,
        'current_steps': [{'ordinal': 4}, {'ordinal': 8}]})
    assert result['fraction'] == .25
    assert result['step_label'] == 'Steps 4, 8 of 12'
    assert result['scope'] == 'Current device sequence'
    assert RunProgressPresentation.summarize_completed_steps({'step_count': 12, 'current_steps': [{'ordinal': 4}]}) == {}
    assert RunProgressPresentation.summarize_completed_steps({'step_count': 12, 'completed_count': 13}) == {}



def test_error_and_cancellation_keep_recorded_fraction_without_advancing():
    saved = {'run_id': 'r', 'state': 'attention', 'step_count': 12, 'completed_count': 3,
             'current_steps': [{'ordinal': 4}],
             'program_steps': [{'statement': 'hold(wells);', 'line': 23, 'protocol': 'p', 'operation': 'env_hold'}]}
    for status in ['waiting', 'cancel_requested', 'cancelled', 'failed', 'needs_reconciliation']:
        value = RunProgressPresentation().build_progress_view({'run_id': 'r', 'status': status,
                                                   'execution_evidence': {'progress': saved}})
        assert value['fraction'] == .25 and not value['busy']
        assert value['statement'] == 'hold(wells);' and value['statement_line'] == 23


def test_two_restarts_keep_original_ordinals_without_rewriting_device_evidence():
    from copy import deepcopy
    def method(identity, steps):
        members = [{'effect_id': s} for s in steps]
        return {'attempt_id': identity, 'context': {'description': {'execution_batch': {'members': members}}}}

    attempts = [method('first', 'ABCDE'), method('second', 'BCDE'), method('third', 'CDE')]
    for step in 'AB':
        attempts.append({'effect_id': step, 'evidence': {'outcome':'completed',
                         'payload': {'completion_coverage':'operator_confirmed_prefix'}}})
    saved = {'run_id':'r','attempt_id':'third','step_count':3,'completed_count':1,
             'state':'observed','current_steps':[{'ordinal':2,'kind':'transfer'}],
             'last_completed_step':{'ordinal':1, 'kind':'transfer'}}
    run = {'run_id':'r', 'status':'waiting', 'execution_evidence':{'progress':saved,'attempts':attempts}}
    original = deepcopy(run)
    view = RunProgressPresentation().build_progress_view(run)
    assert view['step_label'] == 'Step 4 of 5' and view['fraction'] == .6
    assert view['last_completed_step'] == '3/5 · Transfer liquid'
    assert view['confirmed_prefix_count'] == 2 and run == original
    attempts[-1]['evidence']['outcome'] = 'unknown'
    assert RunProgressPresentation().build_progress_view(run)['step_label'] == 'Step 2 of 3'
    saved['attempt_id'] = 'other'
    assert RunProgressPresentation().build_progress_view(run)['scope'] == 'Current device sequence'
