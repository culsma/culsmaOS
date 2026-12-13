from copy import deepcopy
import json

from culsma_os.event_journal.movement import MovementReceipt
from .storage.positions import LabwarePositionRepository, WorkspaceInspectionRepository


class LabwarePositions:
    """Record pending moves and confirmed placements, including legacy imports."""
    def __init__(self, repository: LabwarePositionRepository, snapshot, run_store=None):
        self.repository, self.run_store = repository, run_store
        self.snapshot = deepcopy(snapshot)
        self.capabilities = self.snapshot.motion_capabilities

    def initialize(self, evidence, reservations, pending=None):
        from pathlib import Path
        if not self.capabilities:
            return
        with reservations.station_guard():
            device = self.snapshot.device_id
            if self.repository.get(device) is None and any(
                    Path(store).resolve() != Path(self.run_store).resolve() for store in reservations.run_stores()):
                raise ValueError('STATION_WORKSPACE_LEGACY_AMBIGUOUS')
            self.adopt_legacy(evidence)
            self.repository.initialize(device, self.snapshot.configuration_revision,
                                       self.capabilities['initial_locations'])
            if pending is None:
                pending = evidence.pending_for_device(device)
            for entry in pending:
                attempt, fact = entry.attempt, entry.evidence
                if not MovementReceipt.is_move_attempt(attempt) or attempt.mode != self.snapshot.mode:
                    continue
                if self.registered(attempt.effect_id, fact):
                    evidence.acknowledge(attempt.attempt_id)
                elif fact is not None and fact.outcome == 'rejected':
                    self.reject(attempt, fact)
                    evidence.acknowledge(attempt.attempt_id)
                else:
                    self.record_intent(attempt, fact)

    def adopt_legacy(self, evidence):
        """Only legacy movement proofs can require lookup of a closed action."""
        import hashlib
        legacy = self.repository.legacy_position(self.snapshot.device_id)
        if legacy is not None and self.repository.legacy_verified(self.snapshot.device_id, self.snapshot.mode):
            return
        registrations = {}
        attempts = []
        for effect, record in self.repository.legacy_registrations().items():
            attempt = evidence.find_attempt(effect)
            if (attempt is not None and attempt.context.get('device_id') == self.snapshot.device_id
                    and attempt.mode == self.snapshot.mode and MovementReceipt.is_move_attempt(attempt)):
                attempts.append(attempt)
                registrations[effect] = record
        if legacy is not None:
            self.validate_legacy(legacy, registrations, attempts, evidence)
            digest = hashlib.sha256(json.dumps([legacy, registrations], sort_keys=True).encode()).hexdigest()
            self.repository.adopt(self.snapshot.device_id, legacy, registrations, digest)
            self.repository.mark_legacy_verified(self.snapshot.device_id, self.snapshot.mode, digest)
        elif registrations:
            raise ValueError('STATION_WORKSPACE_LEGACY_INCOMPLETE')

    def record_intent(self, attempt, evidence=None):
        from dataclasses import asdict
        if not MovementReceipt.is_move_attempt(attempt):
            raise ValueError('MOTION_ATTEMPT_INVALID')
        self.repository.record_pending(self.snapshot.device_id, {'attempt': asdict(attempt),
            'run_store': self.run_store,
            'outcome': evidence.outcome if evidence is not None else 'awaiting_evidence'})

    def reject(self, attempt, evidence):
        if (evidence is None or evidence.outcome != 'rejected' or evidence.mode != attempt.mode
                or evidence.run_id != attempt.run_id or evidence.effect_id != attempt.effect_id
                or evidence.attempt_id != attempt.attempt_id):
            raise ValueError('MOTION_REJECTION_UNCONFIRMED')
        self.repository.reject(attempt.effect_id)

    def manual_placement(self, device_id):
        if self.repository.has_manual_update(device_id):
            return self.repository.get(device_id)
        return None

    def require_known(self):
        if self.repository.pending(self.snapshot.device_id):
            raise ValueError('STATION_MOTION_UNCONFIRMED')

    def positions(self):
        initial = self.capabilities.get("initial_locations", {})
        stored = self.repository.get(self.snapshot.device_id)
        if stored is None:
            return 0, deepcopy(initial)
        _, revision, positions = stored
        return revision, positions

    def registered(self, effect_id, evidence=None):
        record = self.repository.registration(effect_id)
        return (record is not None and (evidence is None or
            record["evidence_id"] == evidence.evidence_id and record["effect_id"] == evidence.effect_id))

    def validate_legacy(self, position, registrations, attempts, evidence):
        current = deepcopy(self.capabilities['initial_locations'])
        indexed = {attempt.effect_id: attempt for attempt in attempts}
        intents = []
        for effect, record in registrations.items():
            attempt = indexed.get(effect)
            if attempt is None:
                raise ValueError('STATION_WORKSPACE_LEGACY_PROOF_MISSING')
            fact = evidence.find_evidence(effect)
            intent = MovementReceipt.validate_completion(attempt, fact)
            if record != {'effect_id': effect, 'evidence_id': fact.evidence_id, 'intent': intent}:
                raise ValueError('STATION_WORKSPACE_LEGACY_PROOF_MISMATCH')
            intents.append(intent)
        ordered = sorted(intents, key=lambda intent: intent['position_revision'])
        if [intent['position_revision'] for intent in ordered] != list(range(position[1])):
            raise ValueError('STATION_WORKSPACE_LEGACY_HISTORY_INCOMPLETE')
        for intent in ordered:
            if current.get(intent['labware']) != intent['source'] or intent['destination'] in current.values():
                raise ValueError('STATION_WORKSPACE_LEGACY_POSITION_MISMATCH')
            current[intent['labware']] = intent['destination']
        if current != position[2]:
            raise ValueError('STATION_WORKSPACE_LEGACY_POSITION_MISMATCH')

    def register(self, attempt, evidence):
        self.record_intent(attempt, evidence)
        intent = MovementReceipt.validate_completion(attempt, evidence)
        if self.registered(attempt.effect_id, evidence):
            return
        revision, before = self.positions()
        if revision != intent["position_revision"] or before.get(intent["labware"]) != intent["source"] or intent["destination"] in before.values():
            raise ValueError("MOTION_POSITION_REVISION_CONFLICT")
        after = deepcopy(before)
        after[intent["labware"]] = intent["destination"]
        self.repository.apply(self.snapshot.device_id, self.snapshot.configuration_revision,
            self.capabilities["initial_locations"], revision, after,
            {"effect_id": attempt.effect_id, "evidence_id": evidence.evidence_id, "intent": intent})


class LabwarePositionView:
    def __init__(self, repository: WorkspaceInspectionRepository):
        self.repository = repository

    def inspect(self, device, evidence, resources, run_store):
        from pathlib import Path
        stored = self.repository.position(device.device_id)
        initial = dict(device.motion_capabilities.get('initial_locations', {}))
        revision, positions = (stored[1], stored[2]) if stored else (0, initial)
        status = 'registered' if stored and revision > 0 else ('configured' if positions else 'not_declared')
        reasons = []
        registrations = None
        for operation in evidence.operations:
            attempt, receipt = operation.attempt, operation.evidence
            description = attempt.context.get('description', {})
            if description.get('operation_kind') != 'labware_move' or attempt.mode != device.mode:
                continue
            if receipt is not None and receipt.outcome == 'rejected':
                continue
            if registrations is None:
                registrations = self.repository.registrations()
            record = registrations.get(attempt.effect_id)
            if (receipt is None or receipt.outcome != 'completed' or record is None
                    or record.get('evidence_id') != receipt.evidence_id
                    or record.get('intent') != description.get('motion_intent')
                    or not stored or revision <= description['motion_intent']['position_revision']):
                reasons.append(attempt.effect_id)
        pending = self.repository.pending(device.device_id)
        reasons.extend(record['attempt']['effect_id'] for record in pending)
        scope = self.repository.scope(device.device_id)
        if any(Path(record['run_store']).resolve() != run_store.resolve()
               for record in resources['station_reservations']):
            reasons.append('external_run_store_active')
        elif scope != 'station' and any(
                Path(store).resolve() != run_store.resolve() for store in resources['station_run_stores']):
            reasons.append('external_run_store_history')
        return {'status': 'unknown' if reasons else status, 'basis': status,
                'scope': scope,
                'pending_motion': [{'run_id': record['attempt']['run_id'], 'effect_id': record['attempt']['effect_id'],
                    'attempt_id': record['attempt']['attempt_id'], 'run_store': record['run_store'],
                    'status': record['outcome']} for record in pending],
                'configuration_revision': stored[0] if stored else device.configuration_revision,
                'revision': revision, 'last_confirmed': positions if stored and revision > 0 else None,
                'configured_initial': initial, 'current': None if reasons or not positions else positions,
                'unresolved_motion': list(dict.fromkeys(reasons))}
