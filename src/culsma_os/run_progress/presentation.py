"""Build the English progress view from saved observations and run status."""


class RunProgressPresentation:
    @staticmethod
    def summarize_completed_steps(saved):
        """Count returned batch members, not starts, ordinals or elapsed time."""
        count, completed = saved.get('step_count'), saved.get('completed_count')
        if (type(count) is not int or count <= 0 or type(completed) is not int
                or not 0 <= completed <= count):
            return {}
        ordinals = sorted({s['ordinal'] for s in saved.get('current_steps', [])
                           if type(s.get('ordinal')) is int and 1 <= s['ordinal'] <= count})
        label = (f"Step {ordinals[0]} of {count}" if len(ordinals) == 1 else
                 f"Steps {', '.join(map(str, ordinals))} of {count}" if ordinals else
                 f'{completed} of {count} completed')
        return {'step_label': label, 'step_count': count, 'completed_count': completed,
                'fraction': completed / count, 'scope': 'Current device sequence'}

    operation_titles = {
        'transfer': 'Transfer liquid', 'TransferIntent': 'Transfer liquid',
        'thermal_hold': 'Incubate', 'ThermalHoldIntent': 'Incubate',
        'orbital_shake': 'Shake', 'hhs': 'Heat / shake', 'OrbitalShakeIntent': 'Shake',
        'centrifuge': 'Centrifuge', 'CentrifugeIntent': 'Centrifuge',
        'magnetic_separation': 'Hold on magnet', 'magnetic_release': 'Return from magnet',
        'labware_move': 'Move plate', 'LabwareMoveIntent': 'Move plate',
        'execution_batch': 'Device sequence', 'ExecutionBatchIntent': 'Device sequence',
        'processing_wave': 'Process plates',
    }

    def describe_device_step(self, step, count=None):
        label = self.operation_titles.get(step.get('kind'), str(step.get('kind') or 'Device operation'))
        if step.get('detail'):
            label += ' · ' + step['detail']
        ordinal = step.get('ordinal')
        return f'{ordinal}/{count} · {label}' if ordinal and count else label

    def describe_execution_status(self, status, saved, title):
        state = saved.get('state')
        message = ('Waiting for device feedback.' if state == 'dispatched' else
                   'Device reported a problem; check the instrument and run diagnostics.' if state == 'attention' else
                   'Device call returned; awaiting OS result registration.' if state == 'returned' else
                   'Execution interrupted; review the run result.' if state == 'interrupted' else
                   'Showing the latest device report; no later action is confirmed.')
        unconfirmed = state == 'returned' and saved.get('outcome') not in (None, 'completed')
        if unconfirmed:
            message = 'Device result is not confirmed; review the run diagnostics.'
        titles = {'completed': 'Experiment completed', 'cancelled': 'Experiment cancelled',
                  'failed': 'Experiment failed', 'needs_reconciliation': 'Review required',
                  'paused': 'Experiment paused', 'finalizing': 'Finishing the experiment',
                  'cancel_requested': 'Cancellation requested'}
        if status in titles:
            title = titles[status]
            message = 'Last recorded device progress is retained below.'
        busy = (status in {'running', 'waiting', 'ready', 'preparing', 'finalizing'}
                and state not in {'interrupted', 'attention'} and not unconfirmed)
        status_label = (titles.get(status) or ('Review required' if unconfirmed else
                        {'dispatched': 'Waiting for device', 'attention': 'Device error',
                         'interrupted': 'Interrupted', 'returned': 'Registering result'}.get(state, 'Running')))
        return {'title': title, 'status_label': status_label, 'message': message, 'busy': busy}

    @staticmethod
    def original_sequence_progress(saved, attempts):
        """Map a resumed method onto its original sequence, leaving device observations untouched."""
        if not saved.get('attempt_id') or not attempts:
            return saved
        current = next((a for a in attempts if a.get('attempt_id') == saved['attempt_id']), None)
        if not current:
            return saved

        def members(attempt):
            return attempt.get('context', {}).get('description', {}).get('execution_batch', {}).get('members', [])

        remaining = members(current)
        if not remaining or saved.get('step_count', len(remaining)) != len(remaining):
            return saved
        confirmed = {a['effect_id'] for a in attempts if (a.get('evidence') or {}).get('outcome') == 'completed'
                     and a['evidence'].get('payload', {}).get('completion_coverage') == 'operator_confirmed_prefix'}
        if not confirmed:
            return saved
        # A second interruption can have multiple ancestors. Use the longest
        # matching sequence once, never add offsets from overlapping attempts.
        suffix = [m['effect_id'] for m in remaining]
        offset = 0
        for prior in attempts:
            original = [m['effect_id'] for m in members(prior)]
            prefix = len(original) - len(suffix)
            if (prefix > offset and original[prefix:] == suffix
                    and all(identity in confirmed for identity in original[:prefix])):
                offset = prefix
        completed = saved.get('completed_count', 0)
        if not offset or type(completed) is not int or not 0 <= completed <= len(remaining):
            return saved

        receipt = current.get('evidence') or {}
        if receipt.get('outcome') == 'completed' and receipt.get('attempt_id') == saved['attempt_id']:
            completed = len(remaining)

        def shifted(step):
            ordinal = step.get('ordinal')
            return {**step, 'ordinal': ordinal + offset} if type(ordinal) is int else step

        last = saved.get('last_completed_step')
        return {**saved, 'step_count': offset + len(remaining), 'completed_count': offset + completed,
                'confirmed_prefix_count': offset, 'current_steps': [shifted(s) for s in saved.get('current_steps', [])],
                'last_completed_step': shifted(last) if last else None}

    def build_progress_view(self, run):
        saved = (run.get('execution_evidence') or {}).get('progress')
        if not saved or saved.get('run_id') != run.get('run_id'):
            return None
        saved = self.original_sequence_progress(saved, run['execution_evidence'].get('attempts', []))
        status = run.get('status')
        active = saved.get('current_steps') or []
        count = saved.get('step_count')
        current = ' · '.join(self.describe_device_step(s, count) for s in active)
        last = saved.get('last_completed_step')
        previous = self.describe_device_step(last, count) if last else None
        title = current or self.operation_titles.get(saved.get('operation_kind'), 'Device operation')
        if not current and previous:
            title = f'Last returned step: {previous}'
        execution_status = self.describe_execution_status(status, saved, title)
        statements = list(dict.fromkeys(s['statement'] for s in saved.get('program_steps', [])
                                       if s.get('statement')))
        summary = self.summarize_completed_steps(saved)
        if saved.get('confirmed_prefix_count'):
            summary.update(scope='Original device sequence', confirmed_prefix_count=saved['confirmed_prefix_count'])
        return {**summary,
                'statement': '\n'.join(statements) or None,
                'statement_line': next((s['line'] for s in saved.get('program_steps', []) if s.get('statement')), None),
                **execution_status, 'current_step': current or None,
                'program_step': ' · '.join(
                    f"{s['protocol']}: {s['operation']}" + (f" (line {s['line']})" if s.get('line') else '')
                    for s in saved.get('program_steps', [])) or None,
                'last_completed_step': previous, 'device_action': saved.get('action'),
                'action_state': saved.get('action_state'), 'observed_at': saved.get('observed_at'),
                'reported_at': saved.get('reported_at'), 'source': saved.get('source'),
                'attempt_id': saved.get('attempt_id')}
