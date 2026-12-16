"""User-facing interpretation of existing run facts; never a recovery authority."""


class RunGuidanceInteractor:
    def __init__(self, catalog=None):
        self.catalog = catalog if catalog is not None else self.load_catalog()

    def load_catalog(self):
        import json
        from importlib.resources import files
        from ..models import FaultGuidance, FaultGuidanceCatalog
        values = json.loads(files('culsma_os.program_manager').joinpath('fault_guidance.json').read_text())
        return FaultGuidanceCatalog(tuple(FaultGuidance(reason, **value) for reason,value in values.items()))

    def lookup_reason(self, fault):
        return next((entry for entry in self.catalog.entries if entry.reason == fault.get('reason')), None)

    def describe_fault(self, fault):
        entry = self.lookup_reason(fault)
        context = fault.get('context', {})
        stop = fault.get('stop_observation', {})
        labels = {'device':'Device','module':'Module','channel':'Channel',
                  'planned_location':'Planned position','reported_location':'Device-reported position',
                  'requested':'Requested quantity','available':'Available quantity','unit':'Unit'}
        document = fault.get('native_details', {}).get('diagnostic')
        return {**({'diagnostic': document} if isinstance(document, dict)
                   and document.get('schema') == 'culsma_diagnostic_v1' else {}),
                'code':fault['code'], 'reason':fault.get('reason'),
                'title':entry.title if entry else 'The device reported a problem',
                'check':entry.check if entry else 'Review the original diagnostic with the device specialist; no specific remedy is established.',
                'operation':fault.get('operation_id'), 'basis':fault.get('basis', 'not_reported'),
                'basis_label':{'declared_configuration':'Declared setup', 'model_state':'Simulation model',
                    'device_feedback':'Device feedback', 'trace_replay':'Recorded trace replay',
                    'injected':'Developer test condition'}.get(fault.get('basis'),'Not reported'),
                'facts':{**{labels[key]:value for key,value in context.items() if value is not None},
                    **({'Confirmed stopped scope':stop['scope'], 'Stop evidence reference':stop['evidence_ref']}
                       if stop.get('state')=='confirmed_stopped' else {})},
                'stop_observation':fault.get('stop_observation', {'state':'unknown'})}

    @staticmethod
    def has_completed_receipts(attempts):
        """Offer a recheck only when the recorded device calls have completed."""
        if not attempts:
            return False
        # A staged batch records its aggregate receipt after its child calls.
        parents = {item.get('context', {}).get('description', {}).get('batch_parent')
                   for item in attempts}
        for item in attempts:
            if (item.get('evidence_status') == 'missing' and item.get('effect_id')
                    and item['effect_id'] in parents
                    and 'dispatch_stages' in item.get('context', {}).get('description', {})):
                continue
            if (item.get('evidence_status') != 'recorded'
                    or (item.get('evidence') or {}).get('outcome') != 'completed'):
                return False
        return True

    def describe(self, run):
        status=run.get('status')
        evidence=run.get('execution_evidence')
        recorded=(isinstance(evidence,dict) and evidence.get('schema')=='culsma_run_evidence_v1'
                  and evidence.get('accounting')=='recorded' and isinstance(evidence.get('attempts'),list))
        attempts=evidence['attempts'] if recorded else None
        result=run.get('result') if isinstance(run.get('result'),dict) else {}
        state=result.get('os') if isinstance(result.get('os'),dict) else {}
        unresolved=state.get('unresolved_material_effects')
        before_execution=status in {'failed','rejected'} and attempts==[] and not unresolved
        error=run.get('error') if isinstance(run.get('error'),str) else ''
        summary={'schema':'culsma_run_guidance_v1','kind':'information','actions':[],
                 'device_activity':'none_recorded' if before_execution else 'recorded' if attempts else 'unverified'}
        faults = self.faults(run, attempts)
        if status == 'awaiting_setup' and (state.get('setup') or {}).get('restart'):
            return {**summary, 'kind': 'attention', 'title': 'Confirm the restart conditions',
                    'message': state['setup'].get('scope', 'Review the new loading plan.'),
                    'next_steps': ['Confirm the current state before continuing.']}
        if status == 'needs_reconciliation' and error == 'BATCH_RESTART_REVIEW_REQUIRED':
            return {**summary, 'kind': 'attention', 'title': 'Review the interrupted run',
                    'message': 'The device stopped. Resume opens a fresh loading plan for the remaining steps.',
                    'next_steps': ['Check the completed steps and any partial changes before confirming the new plan.'],
                    'actions': ['resume', 'open_workstation']}
        if status == 'cancelled' and faults:
            guidance = self.fault_guidance(summary, faults, False, True)
            guidance['context']['recovery'] = 'The previous run is closed. Correct the loading and prepare a new run; completed or uncertain liquid transfers must not be replayed without review.'
            guidance['next_steps'] = ['Review the interrupted step and any completed transfers. The old run remains recorded.',
                'After device access is permitted, check the source liquid and replace or clear the affected tip; verify the destination contents.',
                'Open the program from Files and prepare a new loading plan. Check the next unused tip and reconcile source and destination amounts before confirming execution.']
            guidance['actions'] = ['open_workstation', 'open_files', 'refresh']
            return guidance
        if status != 'completed' and faults:
            return self.fault_guidance(summary, faults, before_execution, status in {'needs_reconciliation','reconciliation_required','quarantined'} or bool(unresolved))
        if status=='completed':
            verification = self.pipetting_verification(attempts)
            if verification is not None:
                return {**summary, 'title':'Device actions complete', 'liquid_verification':verification,
                        'message':('Aspiration monitoring passed. Delivered liquid volume was not measured.' if verification == 'passed' else
                                   'Device actions completed. Successful aspiration was not verified by physical monitoring.'), 'next_steps':[]}
            return {**summary,'title':'Experiment complete','message':'The experiment finished. Review the recorded results below.',
                    'next_steps':[]}
        if status == 'needs_reconciliation' and not unresolved and self.has_completed_receipts(attempts):
            return {**summary, 'kind':'attention', 'title':'Check the saved checkpoint',
                    'message':'The worker can recheck recorded receipts and continue this run if the checkpoint is confirmed.',
                    'next_steps':['Check the workstation before resuming. Uncertain actions will not be repeated.'],
                    'actions':['resume','open_workstation']}
        if status in {'needs_reconciliation','reconciliation_required','quarantined'} or unresolved:
            return {**summary,'kind':'attention','title':'Check the station before continuing',
                    'message':'The outcome of an operation is uncertain. Check the device and execution records before deciding what to do next.',
                    'next_steps':['Keep the affected equipment and materials unchanged until the outcome is reviewed.'],
                    'actions':['open_workstation']}
        if before_execution and self.tip_shortage(error):
            return {**summary,'kind':'preparation','title':'More tips are needed',
                    'message':'There were not enough available tips to prepare this attempt. Update the tip supply before starting a new run.',
                    'next_steps':['Replace or replenish the tip box at the workstation.',
                                  'Check supplies again, then open the protocol from Files to start a new run.'],
                    'actions':['replace_tips','refresh','open_files']}
        if before_execution and error.startswith(('BATCH_PREPARATION_REJECTED','PREFLIGHT_','SETUP_')):
            return {**summary,'kind':'preparation','title':'The setup needs attention',
                    'message':'The station could not prepare this experiment. Check the layout, supplies and device configuration.',
                    'next_steps':['Review the workstation and correct the setup before starting a new run.'],
                    'actions':['open_workstation','refresh','open_files']}
        if before_execution:
            return {**summary,'kind':'preparation','title':'The experiment could not start',
                    'message':'Check the program and workstation setup. Technical details are available below if you need more information.',
                    'next_steps':['Correct the program or preparation, then start a new run from Files.'],
                    'actions':['open_workstation','refresh','open_files']}
        if status in {'failed','rejected'}:
            return {**summary,'kind':'attention','title':'The experiment stopped',
                    'message':'The experiment did not finish. Some operations may already have taken place.',
                    'next_steps':['Check the workstation and execution records before starting another run.'],
                    'actions':['open_workstation','refresh']}
        titles={'awaiting_setup':'Prepare the experiment','paused':'Experiment paused','cancelled':'Experiment cancelled',
                'queued':'Waiting for the station','ready':'Preparing the experiment','waiting':'Experiment running',
                'running':'Experiment running','finalizing':'Finishing the experiment'}
        messages={'awaiting_setup':'Review the loading plan, prepare the listed items and confirm when they are ready.',
                  'paused':'The experiment is paused. Completed work remains recorded.',
                  'cancelled':'Further work was cancelled. Review the record for any operations already completed.'}
        return {**summary,'title':titles.get(status,'Checking the experiment'),
                'message':messages.get(status,'Follow the run controls and status below.'),'next_steps':[]}

    def tip_shortage(self, error):
        # Older stored records retained a driver message rather than its typed code.
        # Interpret only known preparation diagnostics, never arbitrary substring matches.
        detail=error
        for prefix in ('BATCH_PREPARATION_REJECTED: ','PRE_DISPATCH_REJECTED: ','GROUP_PRE_DISPATCH_REJECTED: '):
            if detail.startswith(prefix):
                detail=detail.removeprefix(prefix)
                break
        return (detail in {'TRANSFER_TIPS_EXHAUSTED','RESOURCE_CONSUMABLES_INSUFFICIENT'}
                or detail.startswith('No available tip positions are declared for this run.')
                or detail.startswith('Insufficient tips') or detail.startswith('Not enough tips'))


    def faults(self, run, attempts):
        from culsma_os.driver_framework.interactors import DeviceFaultInteractor
        result_data = run.get('result') if isinstance(run.get('result'), dict) else {}
        result = list(result_data.get('os', {}).get('faults', ()))
        for attempt in attempts or ():
            receipt = attempt.get('evidence') or {}
            result.extend(receipt.get('payload', {}).get('faults', ()))
        try:
            return DeviceFaultInteractor().validate(result)
        except (ValueError, TypeError, KeyError):
            return ()

    def fault_guidance(self, summary, faults, before_execution, isolated):
        fault = faults[0]
        details = [self.describe_fault(item) for item in faults]
        specific = self.lookup_reason(fault)
        simulated = all(item['source'] == 'simulation' for item in faults)
        titles = {'TIP_UNAVAILABLE':'Tips need attention', 'LIQUID_INSUFFICIENT':'The liquid supply needs attention',
                  'LIQUID_NOT_DETECTED':'Liquid was not detected', 'DEVICE_NOT_READY':'The device is not ready',
                  'COMMUNICATION_LOST':'The device connection needs attention', 'DEVICE_ERROR':'The device reported a problem'}
        checks = {
            'TIP_UNAVAILABLE': ('Check the declared tip rack and available tip positions.',
                                'Inspect the tip rack and pipette. Replace tips manually only after safe access and prior execution have been confirmed.'),
            'LIQUID_INSUFFICIENT': ('Compare the declared source amount, aspiration volume and pipette capacity.',
                                    'Check the source amount and requested aspiration volume. Add liquid only after safe access and prior execution have been confirmed.'),
            'LIQUID_NOT_DETECTED': ('Check the declared container position and liquid-detection settings.',
                                    'Inspect the liquid, container position and detection settings. A missing liquid signal does not by itself prove the container is empty.'),
            'DEVICE_NOT_READY': ('Check the declared module, plate position and operation preconditions.',
                                 'Inspect the indicated module, plate position and device status using the vendor controls.'),
            'COMMUNICATION_LOST': ('Review the simulator or Agent connection and the original execution record.',
                                   'Check the connection and original device record. A missing reply does not prove the action did not happen.'),
            'DEVICE_ERROR': ('Review the failing simulated operation and its original diagnostic.',
                             'Inspect the device display and original error record; do not infer a remedy from an unclassified error.'),
        }
        unknown = isolated or any(f['execution_state'] in {'unknown','partial'} for f in faults)
        execution = ('Some actions may have completed; the final outcome is unknown.' if unknown
                     else 'The driver reports this attempt was rejected before device execution.')
        operation = fault.get('operation_id') or 'Not supplied by the driver.'
        location = fault.get('location') or 'Not supplied by the driver; no position is inferred.'
        stop = ('No physical instrument was operated by this simulation.' if simulated
                else 'Not confirmed by the driver. Stopping OS dispatch does not confirm the instrument has stopped.')
        if any(item.get('stop_observation',{}).get('state')=='confirmed_stopped' for item in faults):
            stop = 'A scoped stop observation is recorded below. It does not establish that the whole workstation is stopped or safe for manual access.'
        recovery = ('In-place resume is unavailable. The execution outcome requires review; acknowledgement does not authorize replay.' if unknown
                    else 'Correct the setup, then start a new attempt. This attempt has no device execution to resume.')
        next_steps = []
        if unknown:
            next_steps.append('Keep the current simulation result for review; do not replay unknown actions.' if simulated
                              else 'Keep affected materials and equipment unchanged while the execution outcome is reviewed.')
        next_steps.append('This is a simulation condition; no physical handling is required.' if simulated
                          else 'Before touching the instrument, confirm it is stopped and permits manual access using the vendor controls.')
        if specific:
            next_steps.extend(dict.fromkeys(item['check'] for item in details))
        else:
            next_steps.append(checks[fault['code']][0 if simulated else 1])
        next_steps.append('Refresh status reloads recorded information only; it does not inspect hardware or verify an operator correction.')
        if isolated:
            next_steps.append('Execution remains isolated. No automatic retry or vendor resume is available here.')
        message = ('The simulation reported this condition. It is not a physical inspection.' if simulated
                   else 'The driver reported this condition. Review the execution status before handling the instrument.')
        return {**summary, 'kind':'preparation' if before_execution and not unknown else 'attention',
                'title':specific.title if specific else titles[fault['code']], 'message':message, 'faults':list(faults),
                'fault_details':details,
                'context':{'execution':execution,'device_stop':stop,'operation':operation,
                           'location':location,'recovery':recovery},
                'next_steps':next_steps, 'actions':['open_workstation','refresh']}

    def pipetting_verification(self, attempts):
        statuses = []
        for attempt in attempts or ():
            receipt = attempt.get('evidence') or {}
            value = receipt.get('payload', {}).get('liquid_verification')
            if isinstance(value, dict):
                statuses.append(value.get('aspiration', 'unverified'))
        if not statuses:
            return None
        return 'passed' if all(s == 'passed' for s in statuses) else 'unverified'
