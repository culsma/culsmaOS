from dataclasses import asdict
from ..models import ExecutionEvidence, AttemptRecord
from ..repositories.evidence import EvidenceRepository


class EvidenceInteractor:

    def __init__(self, repository: EvidenceRepository, events, usage=None):
        self.repository = repository
        self.events = events
        self.usage = usage

    def record_intent(self, plan, attempt_id):
        attempt = AttemptRecord(
            attempt_id,
            plan.context.run_id,
            plan.effect_id,
            plan.context.mode,
            {
                **asdict(plan.context),
                "description": plan.description,
                "step_id": plan.intent.step_id,
                **({"member_effect_ids": plan.description["member_effect_ids"]} if "member_effect_ids" in plan.description else {}),
            },
        )
        self.repository.record_intent(attempt)
        return attempt

    def find_attempt(self, effect_id):
        return self.repository.find_attempt(effect_id)

    def find_evidence(self, effect_id):
        return self.repository.find_evidence(effect_id)

    def request_cancellation(self, run_id):
        self.repository.request_cancellation(run_id)

    def cancellation_requested(self, run_id):
        return self.repository.cancellation_requested(run_id)

    def find_stop(self, attempt_id):
        return self.repository.find_stop(attempt_id)

    def record_stop(self, attempt, proof):
        if (self.find_attempt_by_id(attempt.attempt_id) != attempt
                or proof.get('attempt_id') != attempt.attempt_id or proof.get('mode') != attempt.mode
                or proof.get('state') != 'stopped' or not isinstance(proof.get('evidence_ref'), str)
                or not proof['evidence_ref'] or not self.cancellation_requested(attempt.run_id)):
            raise ValueError('ATTEMPT_STOP_INVALID')
        old = self.find_stop(attempt.attempt_id)
        if old is not None:
            return old
        # Unknown consumption reserves the planned maximum; it is not a claim
        # that tips were actually picked up. Never reuse a possibly used tip.
        receipt = self.find_evidence(attempt.effect_id)
        requirements = attempt.context.get('description', {}).get('resource_requirements', {})
        if 'child_evidence_ids' in proof and (attempt.context['description'].get('processing_rounds')
                                             or 'dispatch_stages' in attempt.context['description']):
            requirements = {}  # Only the dispatched children physically consumed supplies.
        consumed = receipt.consumed_resources if receipt is not None else {}
        remaining = ({key: max(0, count - consumed.get(key, 0)) for key, count in requirements.items()}
                     if receipt is None or receipt.outcome == 'unknown' else {})
        if any(type(count) is not int or count < 0 for count in remaining.values()):
            raise ValueError('ATTEMPT_STOP_CONSUMPTION_INVALID')
        value = {**proof, 'run_id': attempt.run_id, 'effect_id': attempt.effect_id,
                 'stop_id': attempt.attempt_id + ':stop', 'reserved_consumption': remaining}
        planned = attempt.context.get('description', {}).get('resource_positions', {})
        confirmed = receipt.payload.get('consumable_positions', {}) if receipt is not None else {}
        positions = {}
        for resource, count in remaining.items():
            available = [p for p in planned.get(resource, []) if p not in confirmed.get(resource, [])]
            if count and len(available) == count:
                positions[resource] = available
        value['reserved_positions'] = positions
        self.repository.record_stop(attempt.attempt_id, value)
        self.synchronize_stop_usage(attempt, value)
        return value

    def synchronize_stop_usage(self, attempt, stop):
        if self.usage:
            self.usage.record(ExecutionEvidence(stop['stop_id'], attempt.run_id, attempt.effect_id,
                attempt.attempt_id, attempt.mode, 'unknown', {'stop': stop, 'consumable_positions': stop.get('reserved_positions', {})}, stop['reserved_consumption']),
                attempt.context['device_id'])

    def normalize(self, attempt, receipt):
        matching = (
            receipt.mode == attempt.mode
            and receipt.step_id == attempt.context["step_id"]
            and (
                receipt.configuration_revision
                == attempt.context["configuration_revision"]
            )
        )
        outcome = receipt.outcome if matching else "unknown"
        if outcome not in {"completed", "rejected", "unknown"}:
            raise ValueError("EVIDENCE_OUTCOME_INVALID")
        return ExecutionEvidence(
            f"{attempt.attempt_id}:receipt",
            attempt.run_id,
            attempt.effect_id,
            attempt.attempt_id,
            attempt.mode,
            outcome,
            receipt.payload,
            receipt.consumed_resources,
        )

    def ingest(self, evidence):
        self.repository.ingest(evidence)
        self.synchronize_usage(evidence)
        return evidence

    def record_run_event(self, event):
        self.events.append_once(event)

    def known_run_consumption(self, device_id, run_id):
        totals = {}
        for evidence in self.repository.for_device(device_id):
            if evidence.mode == 'simulation' and evidence.run_id == run_id:
                for resource, count in evidence.consumed_resources.items():
                    totals[resource] = totals.get(resource, 0) + count
        for attempt in self.attempts_for_run(run_id):
            stop = self.find_stop(attempt.attempt_id)
            if stop and attempt.mode == 'simulation' and attempt.context['device_id'] == device_id:
                for resource, count in stop['reserved_consumption'].items():
                    totals[resource] = totals.get(resource, 0) + count
        return totals

    def known_consumption(self, device_id, mode="simulation"):
        totals = {}
        local = self.repository.for_device(device_id)
        stop_ids = []
        for attempt in self.repository.attempts_for_device(device_id):
            stop = self.find_stop(attempt.attempt_id)
            if stop and attempt.mode == mode:
                stop_ids.append(stop['stop_id'])
                for resource, count in stop['reserved_consumption'].items():
                    totals[resource] = totals.get(resource, 0) + count
        for evidence in local:
            if evidence.mode != mode:
                continue
            for resource, count in evidence.consumed_resources.items():
                totals[resource] = totals.get(resource, 0) + count
        if self.usage:
            shared = self.usage.known(device_id, (*tuple(e.evidence_id for e in local), *stop_ids), mode=mode)
            for resource, amount in shared.items():
                totals[resource] = totals.get(resource, 0) + amount
        return totals

    def consumable_position_history(self, device_id, mode, run_id=None):
        if self.usage and run_id is None:
            return self.usage.position_history(device_id, mode)
        history = []
        for attempt in self.attempts_for_device(device_id):
            if attempt.mode != mode or (run_id is not None and attempt.run_id != run_id):
                continue
            receipt = self.find_evidence(attempt.effect_id)
            if receipt is not None:
                history.append({'consumption': receipt.consumed_resources,
                                'positions': receipt.payload.get('consumable_positions', {})})
            stop = self.find_stop(attempt.attempt_id)
            if stop is not None:
                history.append({'consumption': stop['reserved_consumption'],
                                'positions': stop.get('reserved_positions', {})})
        return history

    def find_attempt_by_id(self, attempt_id):
        return self.repository.find_attempt_by_id(attempt_id)

    def complete_group(self, attempt):
        identities = attempt.context.get("member_effect_ids", [])
        members = tuple(self.repository.find_evidence(identity) for identity in identities)
        if not members or any(e is None or e.outcome != "completed" or e.mode != attempt.mode or e.run_id != attempt.run_id for e in members):
            raise ValueError("GROUP_EVIDENCE_INCOMPLETE")
        return self.ingest(ExecutionEvidence(
            f"{attempt.attempt_id}:group-receipt", attempt.run_id, attempt.effect_id,
            attempt.attempt_id, attempt.mode, "completed",
            {"member_evidence_ids": [e.evidence_id for e in members], "aggregate": True}, {},
        ))


    def project_collective_members(self, attempt):
        """Derived coverage facts, never independent channel measurements."""
        shared = self.find_evidence(attempt.effect_id)
        identities = attempt.context.get("member_effect_ids", [])
        description = attempt.context.get("description", {})
        step_ids = description.get("member_step_ids", [])
        if (not description.get("collective") or shared is None or len(step_ids) != len(identities)
                or not identities or shared.run_id != attempt.run_id or shared.mode != attempt.mode):
            raise ValueError("COLLECTIVE_EVIDENCE_INCOMPLETE")
        if shared.outcome == "completed" and shared.payload.get("member_step_ids") != step_ids:
            raise ValueError("COLLECTIVE_EVIDENCE_COVERAGE_INVALID")
        outcomes = shared.payload.get('member_outcomes')
        if outcomes is not None and (not isinstance(outcomes,dict) or set(outcomes)!=set(step_ids)
                or any(v not in ('completed','rejected','unknown') for v in outcomes.values())
                or shared.outcome=='completed' and any(v!='completed' for v in outcomes.values())):
            raise ValueError('COLLECTIVE_MEMBER_OUTCOME_INVALID')
        facts = []
        for identity, step_id in zip(identities, step_ids):
            member_attempt = self.find_attempt(identity)
            if (member_attempt is None or member_attempt.run_id != attempt.run_id
                    or member_attempt.mode != attempt.mode or member_attempt.context.get("step_id") != step_id):
                raise ValueError("COLLECTIVE_MEMBER_INTENT_MISMATCH")
            facts.append(self.ingest(ExecutionEvidence(
                f"{member_attempt.attempt_id}:wave-receipt", attempt.run_id, identity,
                member_attempt.attempt_id, attempt.mode, outcomes[step_id] if outcomes is not None else shared.outcome,
                {"shared_evidence_id": shared.evidence_id, "evidence_scope": "derived_wave_member",
                 "member_step_id": step_id,
                 "shared_feedback": shared.payload.get("os_feedback")}, {})))
        return tuple(facts)


    def attempts_for_run(self, run_id):
        return self.repository.attempts_for_run(run_id)

    def synchronize_usage(self, evidence):
        if self.usage:
            attempt = self.find_attempt(evidence.effect_id)
            self.usage.record(evidence, attempt.context["device_id"])

    def synchronize_device_usage(self, device_id):
        for evidence in self.repository.for_device(device_id):
            self.synchronize_usage(evidence)
        for attempt in self.repository.attempts_for_device(device_id):
            stop = self.find_stop(attempt.attempt_id)
            if stop:
                self.synchronize_stop_usage(attempt, stop)


    def record_logical_completion(self, completion):
        if (completion.mode not in ("simulation", "physical") or completion.payload.get("device_action") is not False
                or completion.payload.get("completion_kind") != "logical"):
            raise ValueError("LOGICAL_COMPLETION_INVALID")
        self.repository.record_logical_completion(completion)
        return completion

    def find_logical_completion(self, effect_id):
        return self.repository.find_logical_completion(effect_id)

    def find_completion(self, effect_id):
        logical = self.find_logical_completion(effect_id)
        physical = self.find_evidence(effect_id)
        if logical is not None and (physical is not None or self.find_attempt(effect_id) is not None):
            raise ValueError("LOGICAL_PHYSICAL_CONFLICT")
        return logical if logical is not None else physical

    def attempts_for_device(self, device_id):
        return self.repository.attempts_for_device(device_id)


    def project_batch_member(self, parent, descriptor):
        from copy import deepcopy
        from hashlib import sha256
        import json
        stored = self.find_attempt(parent.effect_id)
        same = stored is not None and json.dumps(asdict(stored), sort_keys=True) == json.dumps(asdict(parent), sort_keys=True)
        root = self.find_evidence(parent.effect_id)
        saved = parent.context['description']['execution_batch']['members']
        if (not same or root is None
                or root.mode != parent.mode or root.mode not in ('simulation', 'physical') or root.outcome != 'completed'
                or descriptor not in saved):
            raise ValueError('BATCH_MEMBER_EVIDENCE_INCOMPLETE')
        stage_id = descriptor.get('stage_effect_id')
        if stage_id is not None:
            stage = self.find_evidence(stage_id)
            submitted = self.find_attempt(stage_id)
            if (stage is None or submitted is None or stage.run_id != parent.run_id or stage.mode != parent.mode
                    or stage.outcome != 'completed' or stage.evidence_id not in root.payload.get('stage_receipts', ())
                    or submitted.context['description'].get('batch_parent') != parent.effect_id
                    or descriptor['step_id'] not in submitted.context['description']['member_step_ids']):
                raise ValueError('BATCH_STAGE_RECEIPT_MISMATCH')
            root = stage
        identity = descriptor['effect_id']
        child_id = parent.attempt_id + '/member/' + sha256(identity.encode()).hexdigest()[:24]
        context = {**deepcopy(parent.context), 'step_id': descriptor['step_id'],
                   'description': deepcopy(descriptor['description'])}
        context.pop('member_effect_ids', None)
        owner = descriptor['description'].get('parent_effect_id')
        if owner is not None:
            if owner not in parent.context['member_effect_ids']:
                raise ValueError('BATCH_ROUND_PARENT_UNKNOWN')
            # Every round shares the one material registration of its CULS step.
            context['member_effect_ids'] = [owner]
        child = AttemptRecord(child_id, parent.run_id, identity, parent.mode, context)
        self.repository.record_intent(child)
        payload = {**deepcopy(root.payload), 'operation_kind': descriptor['description']['operation_kind'],
                   'shared_evidence_id': root.evidence_id,
                   'completion_coverage': 'derived_from_batch', 'root_effect_id': parent.effect_id}
        if descriptor['description']['operation_kind'] == 'magnetic_release':
            payload.update(request=deepcopy(descriptor['description']['request']),
                           module_id=descriptor['description']['module_id'],
                           phases=deepcopy(descriptor['description']['phases']))
        if descriptor['description']['operation_kind'] == 'labware_move':
            intent = descriptor['description']['motion_intent']
            payload.update(operation_kind='labware_move', phases={'move': 'returned'},
                request={key: intent[key] for key in ('step_id','labware','source','destination','position_revision')})
        evidence = ExecutionEvidence(child_id+':receipt', parent.run_id, identity, child_id,
                                     parent.mode, 'completed', payload, {})
        self.ingest(evidence)
        return child, evidence
