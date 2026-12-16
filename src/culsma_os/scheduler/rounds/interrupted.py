"""Join a stopped dispatch to the same program, through a fresh loading review."""
from culsma_os.program_manager.models import PendingEffectGroup


class InterruptedBatch:
    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.journal = scheduler.evidence

    @staticmethod
    def members(unit):
        return unit.members if isinstance(unit, PendingEffectGroup) else (unit,)

    def boundary(self, attempt, candidate):
        manifest, units = self.scheduler.restore_batch(attempt)
        return self.split(manifest, units, candidate)

    def split(self, manifest, units, candidate):
        count = len(candidate['returned_step_ids'])
        returned = manifest['members'][:count]
        # A condition can cross the boundary only with its original release.
        effects = []
        retained = {}
        inherited = manifest['members'][0]['description'].get('initial_condition')
        if inherited:
            producer = inherited['producer_step_id']
            release = next((row for row in manifest['members']
                            if row['description'].get('system_effect') == 'condition_release'
                            and row['description']['request']['producer_step_id'] == producer), None)
            if release is None:
                return None
            retained[release['effect_id'].removesuffix('/condition-release')] = inherited
        for row in returned:
            description = row['description']
            if description.get('system_effect') == 'condition_release':
                retained.pop(row['effect_id'].removesuffix('/condition-release'), None)
                continue
            if description.get('retained_condition'):
                retained[row['effect_id']] = {'module_id': description['module_id'],
                    'producer_step_id': row['step_id'], **description['retained_condition']}
            effects.append(row['effect_id'])
        releases = {row['effect_id'] for row in manifest['members'][count+1:]
                    if row['description'].get('system_effect') == 'condition_release'}
        if len(retained) > 1 or any(key + '/condition-release' not in releases for key in retained):
            return None
        ordered = []
        for i, unit in enumerate(units[:-1], 1):
            ordered.extend(m.effect_id for m in self.members(unit))
            if ordered == effects:
                next_member = self.members(units[i])[0]
                if next_member.effect_id == manifest['members'][count]['effect_id']:
                    return units[:i], returned, next_member, list(retained.values())
        return None

    def prepare(self, run_id):
        setup = self.scheduler.tasks.setup
        if not setup or not setup.enabled() or self.journal.cancellation_requested(run_id):
            return None
        attempt = self.scheduler.root_attempt(run_id)
        if not attempt:
            return None
        candidate = attempt.restart_candidate(self.journal.find_evidence(attempt.effect_id))
        if not candidate:
            return None
        boundary = self.boundary(attempt, candidate)
        if not boundary:
            return None
        prefix, _, next_member, conditions = boundary
        stop = self.journal.find_stop(attempt.attempt_id)
        if not stop:
            # Close just the previous device job. The OS run remains open.
            proof = self.scheduler.operations.gateway.cancel_attempt(attempt)
            if proof.get('state') != 'stopped' or not proof.get('evidence_ref'):
                raise ValueError('ATTEMPT_STOP_INVALID')
            stop = self.scheduler.resource.system_state.apply_stop(attempt, {
                **proof, 'restart_candidate': candidate})
        if stop.get('restart_candidate') != candidate:
            raise ValueError('ATTEMPT_STOP_INVALID')
        self.scheduler.resource.settle_stop(attempt, stop)
        return setup.plan_restart(run_id, attempt, {**candidate, 'conditions': conditions}, prefix, next_member)

    def committed(self, attempt):
        stop = self.journal.find_stop(attempt.attempt_id)
        if not stop or not stop.get('restart_candidate'):
            return False
        # The checkpoint is the commit boundary, even after a later dispatch.
        data, _ = self.scheduler.execution.host.restore(self.scheduler.tasks.get(attempt.run_id).checkpoint)
        confirmed = {r.effect_id for r in data['confirmed']}
        if not confirmed:
            return False
        manifest = attempt.context['description']['execution_batch']
        units = self.scheduler.execution.restore_batch(manifest)
        boundary = self.split(manifest, units, stop['restart_candidate'])
        return bool(boundary and all(unit.effect_id in confirmed for unit in boundary[0]))

    def resolve_confirmed_prefix(self, run_id, plan):
        """Resolve only the steps attested during setup. Never dispatch or advance here."""
        restart = plan['restart']
        attempt = self.scheduler.root_attempt(run_id)
        if (not attempt or attempt.attempt_id != restart['attempt_id']
                or self.journal.cancellation_requested(run_id)):
            raise ValueError('SETUP_STATE_INVALID')
        candidate = attempt.restart_candidate(self.journal.find_evidence(attempt.effect_id))
        stop = self.journal.find_stop(attempt.attempt_id)
        if not candidate or not stop or stop.get('restart_candidate') != candidate:
            raise ValueError('ATTEMPT_STOP_INVALID')
        boundary = self.boundary(attempt, candidate)
        if not boundary:
            raise ValueError('BATCH_REPLAY_MISMATCH')
        prefix, returned, _, conditions = boundary
        if (any(restart.get(key) != value for key, value in candidate.items())
                or conditions != restart['conditions']
                or [unit.effect_id for unit in prefix] != restart['unit_ids']):
            raise ValueError('BATCH_REPLAY_MISMATCH')
        facts = {}
        for descriptor in returned:
            _, fact = self.journal.project_batch_member(attempt, descriptor, attestation=plan['confirmation'])
            facts[descriptor['effect_id']] = fact
        resolutions = self.scheduler.resolve_units(run_id, prefix, facts)
        return tuple(zip(prefix, resolutions, strict=True))
