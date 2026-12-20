"""Certify a concrete physical ordering with the existing language material evaluator."""
from copy import deepcopy
from culsma.runtime.material.compute import MaterialCompute
from ..models import ProjectedMaterialEffect


class GroupProjectionInteractor:
    def __init__(self, codec, material=None):
        self.codec = codec
        self.material = material or MaterialCompute()

    def prepare(self, pending, waves):
        members = pending.members
        identities = [m.prepared.runtime_step.step_id for m in members]
        order = [i for wave in waves for i in wave["member_step_ids"]]
        if (not members or len(order) != len(members) or len(set(order)) != len(members)
                or set(order) != set(identities)):
            raise ValueError("TRANSFER_REORDER_COVERAGE_INVALID")
        reordered = order != identities
        # Independently certify the recorded proposals. Only a different
        # physical order needs a second projection.
        logical = deepcopy(pending.before_material_state)
        for member in members:
            if (member.prepared.runtime_step.op != "Mutation"
                    or reordered and set(member.prepared.runtime_step.gate or {}) - {"entry_kind", "entry_name"}):
                raise ValueError("TRANSFER_REORDER_PROFILE_UNSUPPORTED")
            original = member.prepared.material_result
            if original is None or not original.ok or member.before_material_state != logical:
                raise ValueError("TRANSFER_REORDER_PROPOSAL_INVALID")
            result = self.material.apply_step(member.prepared.runtime_step, logical)
            if not result.ok or result.material_state != original.material_state:
                raise ValueError("TRANSFER_REORDER_REFERENCE_MISMATCH")
            logical = result.material_state
        if reordered:
            self.require_independent_reordering(members, order)
        by_step = dict(zip(identities, members))
        physical = deepcopy(pending.before_material_state)
        projections = []
        for step_id in order:
            member = by_step[step_id]
            before = deepcopy(physical)
            if reordered:
                result = self.material.apply_step(member.prepared.runtime_step, physical)
                if not result.ok:
                    raise ValueError("TRANSFER_REORDER_NOT_EQUIVALENT")
                physical = result.material_state
            else:
                physical = member.prepared.material_result.material_state
            projections.append(ProjectedMaterialEffect(member.effect_id, before, deepcopy(physical),
                self.codec.fingerprint(member.prepared.material_result.material_state)))
        if physical != logical:
            raise ValueError("TRANSFER_REORDER_NOT_EQUIVALENT")
        return tuple(projections)

    def require_independent_reordering(self, members, order):
        """Every inverted pair must commute at its material endpoints."""
        physical_index = {step_id: i for i, step_id in enumerate(order)}
        preceding = []
        for member in members:
            delta = member.prepared.material_result.delta
            target = delta["target"]
            sources = {source["source"] for source in delta["sources"]}
            position = physical_index[member.prepared.runtime_step.step_id]
            for previous, written, read in preceding:
                if previous > position and (target == written or target in read or written in sources):
                    raise ValueError("TRANSFER_REORDER_DEPENDENCY_INVALID")
            preceding.append((position, target, sources))

    def certificate(self, pending, projections):
        return {"rule": "material_replay_equivalence_v1",
                "initial": self.codec.fingerprint(pending.before_material_state),
                "final": self.codec.fingerprint(projections[-1].after),
                "semantic_effect_ids": [m.effect_id for m in pending.members],
                "physical_effect_ids": [p.effect_id for p in projections]}
