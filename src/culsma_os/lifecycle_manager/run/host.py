from .context import SemanticHostPort
from copy import deepcopy


class RunHost:

    def __init__(self, tasks, host: SemanticHostPort, state, codec=None, material=None):
        self.tasks = tasks
        self.host = host
        self.state = state
        self.material = material
        from .checkpoint import RunCheckpoint
        self.codec = codec or RunCheckpoint()

    def prepare_dispatch(self, run_id):
        record = self.tasks.get(run_id)
        if record.status != "ready":
            return record
        if self.tasks.setup is not None:
            self.tasks.setup.require_dispatch(run_id)
        checkpoint = self.host.prepare_next_action(record.checkpoint)
        data = self.host.decode_checkpoint(checkpoint)
        if data["pending"]:
            return self.state.mark_waiting(run_id, checkpoint)
        outcome = "succeeded" if self.host.build_result(data).ok else "failed"
        if outcome == 'succeeded' and self.material is not None and data['confirmed']:
            last = data['confirmed'][-1].resolution
            from culsma_os.program_manager.models import GroupEffectResolution
            if isinstance(last, GroupEffectResolution):
                last = last.members[-1]
            self.material.adopt_declared_state(run_id, last.mode, run_id + ':final-declarations',
                last.proposed_state_fingerprint, data['state'].artifacts.get('material_state', {'containers': {}}))
        return self.state.begin_finalization(run_id, checkpoint, outcome)

    def get_pending_action(self, run_id):
        return self.host.get_pending_action(self.tasks.get(run_id).checkpoint)

    def get_result(self, run_id):
        return self.host.get_result(self.tasks.get(run_id).checkpoint)

    def get_confirmed_ids(self, run_id):
        data = self.host.decode_checkpoint(self.tasks.get(run_id).checkpoint)
        return frozenset(record.effect_id for record in data["confirmed"])

    def get_allocations(self, run_id):
        """Return allocation definitions; pending material state determines existence."""
        from culsma.pipeline.plan_nodes import PlanStepTree
        data = self.host.decode_checkpoint(self.tasks.get(run_id).checkpoint)
        return tuple(
            deepcopy(step)
            for protocol in data["plan"].plans
            for step in PlanStepTree.leaves(protocol.steps)
            if step.op == "AllocContainer"
        )

    def get_status(self, run_id):
        return self.tasks.get(run_id).status

    def project_batch(self, run_id):
        from .projection import RunProjection
        return RunProjection(self.host).project_remaining_actions(self.tasks.get(run_id).checkpoint)

    def build_initial_material(self, members):
        """Workspace reservation only; never registers projected future material."""
        containers, plates = {}, {}
        for member in members:
            physical = member.physical_material_state()
            for identity, container in physical.get('containers', {}).items():
                containers.setdefault(identity, deepcopy(container))
            for identity, plate in member.before_material_state.get('plates', {}).items():
                if identity in plates and plates[identity] != plate:
                    raise ValueError('BATCH_PLATE_DECLARATION_CONFLICT')
                plates[identity] = deepcopy(plate)
        return {'containers': containers, 'plates': plates}

    def describe_batch(self, units):
        return {'units': self.codec.dumps(units), 'units_fingerprint': self.codec.fingerprint(units)}

    def restore_batch(self, manifest):
        from culsma_os.program_manager.models import PendingEffect, PendingEffectGroup
        units = self.codec.loads(manifest['units'])
        if (not isinstance(units, tuple) or not units
                or any(not isinstance(unit, (PendingEffect, PendingEffectGroup)) for unit in units)
                or self.codec.fingerprint(units) != manifest['units_fingerprint']):
            raise ValueError('BATCH_REPLAY_MISMATCH')
        return units

    def verify_batch_snapshot(self, run_id, manifest, units):
        from hashlib import sha256
        checkpoint = self.tasks.get(run_id).checkpoint
        if self.host.batch_applied(checkpoint, tuple(unit.effect_id for unit in units)):
            return
        if sha256(checkpoint.encode()).hexdigest() != manifest['initial_checkpoint']:
            raise ValueError('BATCH_SNAPSHOT_STALE')
