"""Close software ownership without inventing an experimental completion."""


class RunCancellation:
    def __init__(self, evidence, gateway, system_state=None):
        self.system_state = system_state
        self.evidence, self.gateway = evidence, gateway

    def reconcile(self, run_id):
        if not self.evidence.cancellation_requested(run_id):
            return
        attempts = self.evidence.attempts_for_run(run_id)
        # These parents represent OS control flow. Only their children were sent to the device.
        round_parents = [a for a in attempts if a.context.get('description', {}).get('processing_rounds') is True
                         or 'dispatch_stages' in a.context.get('description', {})]
        device_attempts = [attempt for attempt in attempts if attempt not in round_parents]
        for attempt in device_attempts:
            self.reconcile_device_stop(attempt, device_attempts)
        for parent in round_parents:
            if self.evidence.find_evidence(parent.effect_id) or self.evidence.find_stop(parent.attempt_id):
                continue
            proof = self.processing_round_stop_proof(parent, attempts)
            if proof is not None:
                self.system_state.apply_stop(parent, proof)

    def reconcile_device_stop(self, attempt, device_attempts):
        receipt = self.evidence.find_evidence(attempt.effect_id)
        if self.evidence.find_stop(attempt.attempt_id) or (receipt and receipt.outcome in ('completed', 'rejected')):
            return
        # Collective members share the actual parent's dispatch. Their stop
        # is derived only after that parent has a durable stop observation.
        parent = next((a for a in device_attempts if attempt.effect_id in a.context.get('member_effect_ids', ())
                       and self.evidence.find_stop(a.attempt_id)), None)
        if parent:
            stopped = self.evidence.find_stop(parent.attempt_id)
            proof = {'attempt_id': attempt.attempt_id, 'mode': attempt.mode, 'state': 'stopped',
                     'evidence_ref': stopped['stop_id'], 'parent_attempt_id': parent.attempt_id}
        else:
            try:
                proof = self.gateway.cancel_attempt(attempt)
            except ValueError as error:
                if str(error) == 'DEVICE_CANCELLATION_UNSUPPORTED' and receipt is None:
                    return  # Existing synchronous devices may still finish this call.
                raise
        self.system_state.apply_stop(attempt, proof)

    def processing_round_stop_proof(self, parent, attempts):
        """Return stop proof only after every dispatched child has settled."""
        references = []
        for child in attempts:
            if not (child.effect_id.startswith(parent.effect_id + '/round/') or child.context['description'].get('batch_parent') == parent.effect_id):
                continue
            receipt = self.evidence.find_evidence(child.effect_id)
            stop = self.evidence.find_stop(child.attempt_id)
            if stop:
                references.append(stop['stop_id'])
            elif receipt and receipt.outcome in ('completed', 'rejected'):
                references.append(receipt.evidence_id)
            else:
                return None
        return {'attempt_id': parent.attempt_id, 'mode': parent.mode, 'state': 'stopped',
                'evidence_ref': parent.attempt_id + ':round-dispatch-closed', 'child_evidence_ids': references}

    def stopped_fault_requires_cancellation(self, run_id):
        """A stopped device fault ends dispatch; normal cancellation still verifies ownership."""
        from culsma_os.driver_framework.interactors import DeviceFaultInteractor
        for attempt in self.evidence.attempts_for_run(run_id):
            receipt = self.evidence.find_evidence(attempt.effect_id)
            if (receipt is None or receipt.outcome != 'unknown' or receipt.mode != 'physical'
                    or receipt.attempt_id != attempt.attempt_id or receipt.run_id != run_id):
                continue
            if 'restart_candidate' in receipt.payload and attempt.restart_candidate(receipt) is not None:
                continue  # preserve an interrupted method for explicit loading review
            try:
                faults = DeviceFaultInteractor().validate(receipt.payload.get('faults', []))
            except (ValueError, TypeError, KeyError):
                continue
            if any(f.get('basis') == 'device_feedback' and f.get('source') == 'driver'
                   and f.get('stop_observation', {}).get('state') == 'confirmed_stopped' for f in faults):
                return True
        return False
