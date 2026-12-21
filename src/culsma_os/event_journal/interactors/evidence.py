from dataclasses import asdict
from ..models import ExecutionEvidence, AttemptRecord, ReceiptOutcome
from ..repositories.evidence import EvidenceRepository
from culsma_os.resource_manager.models import ConsumableContract, ConsumableHistory


class EvidenceInteractor:

    def __init__(self, repository: EvidenceRepository, events, usage=None, *, batch_fields=None, include=None):
        self.include = include
        self.batch_fields = batch_fields
        self.repository = repository
        self.events = events
        self.usage = usage

    def record_intent(self, plan, attempt_id, *, state_owner=None):
        attempt = AttemptRecord(
            attempt_id,
            plan.context.run_id,
            plan.effect_id,
            plan.context.mode,
            {
                **asdict(plan.context),
                **({"state_owner": state_owner} if state_owner is not None else {}),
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

    def acknowledge(self, attempt_id):
        self.repository.acknowledge(attempt_id)

    def request_cancellation(self, run_id):
        self.repository.request_cancellation(run_id)

    def cancellation_requested(self, run_id):
        return self.repository.cancellation_requested(run_id)

    def find_stop(self, attempt_id):
        return self.repository.find_stop(attempt_id)

    def record_stop(self, attempt, proof, reserved, positions):
        import json
        stored = self.find_attempt_by_id(attempt.attempt_id)
        restart = proof.get('restart_candidate')
        if restart is not None:
            candidate = attempt.restart_candidate(self.find_evidence(attempt.effect_id))
            if restart != candidate:
                raise ValueError('ATTEMPT_STOP_INVALID')
        # A live plan can contain tuples. SQLite returns their JSON array representation.
        if (stored is None or asdict(stored) != json.loads(json.dumps(asdict(attempt)))
                or proof.get('attempt_id') != attempt.attempt_id or proof.get('mode') != attempt.mode
                or proof.get('state') != 'stopped' or not isinstance(proof.get('evidence_ref'), str)
                or not proof['evidence_ref'] or (restart is None and not self.cancellation_requested(attempt.run_id))):
            raise ValueError('ATTEMPT_STOP_INVALID')
        old = self.find_stop(attempt.attempt_id)
        if old is not None:
            return old
        value = {**proof, 'run_id': attempt.run_id, 'effect_id': attempt.effect_id,
                 'stop_id': attempt.attempt_id + ':stop', 'reserved_consumption': reserved,
                 'reserved_positions': positions}
        self.repository.record_stop(attempt.attempt_id, value)
        return value

    def normalize(self, attempt, receipt):
        matching = (
            receipt.mode == attempt.mode
            and receipt.step_id == attempt.context["step_id"]
            and (
                receipt.configuration_revision
                == attempt.context["configuration_revision"]
            )
        )
        outcome = receipt.outcome if matching else ReceiptOutcome.UNKNOWN
        items = getattr(receipt, 'consumables', None)
        return ExecutionEvidence(
            f"{attempt.attempt_id}:receipt",
            attempt.run_id,
            attempt.effect_id,
            attempt.attempt_id,
            attempt.mode,
            outcome,
            receipt.payload,
            consumed_resources=receipt.consumed_resources if items is None else None,
            consumables=items,
        )

    def ingest(self, evidence):
        self.repository.ingest(evidence)
        return evidence

    def record_run_event(self, event):
        self.events.append_once(event)

    def known_run_consumption(self, device_id, run_id):
        totals = {}
        attempts = [a for a in self.attempts_for_run(run_id)
                    if a.mode == 'simulation' and a.context['device_id'] == device_id
                    and (self.include is None or self.include(a))]
        for attempt in attempts:
            evidence = self.find_evidence(attempt.effect_id)
            if evidence and attempt.matches_evidence(evidence):
                for item in evidence.consumables:
                    totals[item.resource_id] = totals.get(item.resource_id, 0) + item.quantity
        for attempt in attempts:
            stop = self.find_stop(attempt.attempt_id)
            if stop:
                for resource, count in stop['reserved_consumption'].items():
                    totals[resource] = totals.get(resource, 0) + count
        return totals

    def known_consumption(self, device_id, mode="simulation"):
        totals = {}
        attempts = self.attempts_for_device(device_id)
        identities = {attempt.attempt_id for attempt in attempts}
        local = [e for e in self.repository.for_device(device_id) if e.attempt_id in identities]
        stop_ids = []
        for attempt in attempts:
            stop = self.find_stop(attempt.attempt_id)
            if stop and attempt.mode == mode:
                stop_ids.append(stop['stop_id'])
                for resource, count in stop['reserved_consumption'].items():
                    totals[resource] = totals.get(resource, 0) + count
        for evidence in local:
            if evidence.mode != mode:
                continue
            for item in evidence.consumables:
                totals[item.resource_id] = totals.get(item.resource_id, 0) + item.quantity
        if self.usage:
            shared = self.usage.known(device_id, (*tuple(e.evidence_id for e in local), *stop_ids), mode=mode)
            for resource, amount in shared.items():
                totals[resource] = totals.get(resource, 0) + amount
        return totals

    def consumable_position_history(self, device_id, mode, run_id=None) -> list[ConsumableHistory]:
        if self.usage and run_id is None:
            return self.usage.position_history(device_id, mode)
        history = []
        attempts = self.attempts_for_device(device_id) if run_id is None else self.attempts_for_run(run_id)
        for attempt in attempts:
            if (attempt.mode != mode or attempt.context['device_id'] != device_id
                    or (self.include is not None and not self.include(attempt))):
                continue
            receipt = self.find_evidence(attempt.effect_id)
            if receipt is not None:
                history.append(ConsumableContract.history(receipt.consumables))
            stop = self.find_stop(attempt.attempt_id)
            if stop is not None:
                history.append(ConsumableHistory(consumption=stop['reserved_consumption'],
                                                 positions=stop.get('reserved_positions', {})))
        return history

    def find_attempt_by_id(self, attempt_id):
        return self.repository.find_attempt_by_id(attempt_id)

    def complete_group(self, attempt):
        identities = attempt.context.get("member_effect_ids", [])
        members = tuple(self.repository.find_evidence(identity) for identity in identities)
        if not members or any(e is None or e.outcome != ReceiptOutcome.COMPLETED or e.mode != attempt.mode or e.run_id != attempt.run_id for e in members):
            raise ValueError("GROUP_EVIDENCE_INCOMPLETE")
        return self.ingest(ExecutionEvidence(
            f"{attempt.attempt_id}:group-receipt", attempt.run_id, attempt.effect_id,
            attempt.attempt_id, attempt.mode, ReceiptOutcome.COMPLETED,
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
        if shared.outcome == ReceiptOutcome.COMPLETED and shared.payload.get("member_step_ids") != step_ids:
            raise ValueError("COLLECTIVE_EVIDENCE_COVERAGE_INVALID")
        outcomes = shared.payload.get('member_outcomes')
        if outcomes is not None and (not isinstance(outcomes,dict) or set(outcomes)!=set(step_ids)
                or any(v not in tuple(ReceiptOutcome) for v in outcomes.values())
                or shared.outcome == ReceiptOutcome.COMPLETED and any(v != ReceiptOutcome.COMPLETED for v in outcomes.values())):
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

    def pending_for_device(self, device_id):
        return self.repository.pending_for_device(device_id)

    def attempts_for_device(self, device_id):
        attempts = self.repository.attempts_for_device(device_id)
        if self.include is None:
            return attempts
        return tuple(a for a in attempts if self.include(a))


    def project_batch_member(self, parent, descriptor, *, attestation=None):
        from copy import deepcopy
        from hashlib import sha256
        import json
        stored = self.find_attempt(parent.effect_id)
        same = stored is not None and json.dumps(asdict(stored), sort_keys=True) == json.dumps(asdict(parent), sort_keys=True)
        root = self.find_evidence(parent.effect_id)
        saved = parent.context['description']['execution_batch']['members']
        if attestation is not None:
            stop = self.find_stop(parent.attempt_id)
            candidate = parent.restart_candidate(root)
            if (not candidate or not stop or stop.get('restart_candidate') != candidate
                    or descriptor['step_id'] not in candidate['returned_step_ids']
                    or attestation.get('source') != 'operator_attestation'
                    or attestation.get('attempt_id') != parent.attempt_id):
                raise ValueError('BATCH_MEMBER_EVIDENCE_INCOMPLETE')
        if (not same or not parent.matches_evidence(root)
                or root.mode not in ('simulation', 'physical') or (root.outcome != ReceiptOutcome.COMPLETED and attestation is None)
                or descriptor not in saved):
            raise ValueError('BATCH_MEMBER_EVIDENCE_INCOMPLETE')
        stage_id = descriptor.get('stage_effect_id')
        if stage_id is not None:
            stage = self.find_evidence(stage_id)
            submitted = self.find_attempt(stage_id)
            if (submitted is None or not submitted.matches_evidence(stage) or stage.run_id != parent.run_id or stage.mode != parent.mode
                    or stage.outcome != ReceiptOutcome.COMPLETED or stage.evidence_id not in root.payload.get('stage_receipts', ())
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
        description = context['description']
        fields = self.batch_fields(deepcopy(description)) if self.batch_fields else {}
        payload = {**deepcopy(root.payload), **fields, 'operation_kind': description['operation_kind'],
                   'shared_evidence_id': root.evidence_id,
                   'completion_coverage': 'derived_from_batch', 'root_effect_id': parent.effect_id}
        if attestation is not None:
            payload = {**fields, 'operation_kind': description['operation_kind'],
                       'completion_coverage': 'operator_confirmed_prefix', 'root_effect_id': parent.effect_id,
                       'shared_evidence_id': root.evidence_id, 'confirmation': deepcopy(attestation)}
        self.repository.record_intent(child)
        evidence = ExecutionEvidence(child_id+':receipt', parent.run_id, identity, child_id,
                                     parent.mode, ReceiptOutcome.COMPLETED, payload, {})
        self.ingest(evidence)
        return child, evidence
