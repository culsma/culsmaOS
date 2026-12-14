"""Validate the bindings and routes supplied with a program."""
from copy import deepcopy


class WorkspaceProfileInteractor:
    """Validate program-local bindings/routes without knowing a vendor or device."""
    def validate(self, identity, plan, bindings, routes):
        from copy import deepcopy
        from culsma.pipeline.plan_nodes import PlanStepTree
        if type(identity) is not str or not identity.strip():
            raise ValueError('WORKSPACE_PROFILE_INVALID')
        steps = tuple(s for p in plan.plans for s in PlanStepTree.leaves(p.steps))
        allocations = {s.step_id for s in steps if s.op == 'AllocContainer'}
        if not isinstance(bindings, dict) or set(bindings) != allocations:
            raise ValueError('WORKSPACE_BINDINGS_MISMATCH')
        addresses = set()
        for address in bindings.values():
            if (not isinstance(address, dict) or set(address) != {'labware', 'well'}
                    or any(type(address[k]) is not str or not address[k] for k in ('labware', 'well'))):
                raise ValueError('WORKSPACE_PROFILE_INVALID')
            value = address['labware'], address['well']
            if value in addresses:
                raise ValueError('WORKSPACE_LOCATION_CONFLICT')
            addresses.add(value)
        scalar = {s.step_id for p in plan.plans for s in p.steps if s.op in {'Mutation', 'env_hold', 'agit', 'sep', 'frac'}}
        if not isinstance(routes, dict) or set(routes) - scalar:
            raise ValueError('WORKSPACE_ROUTE_INVALID')
        labware = {address[0] for address in addresses}
        for moves in routes.values():
            if not isinstance(moves, list) or not moves:
                raise ValueError('WORKSPACE_ROUTE_INVALID')
            for move in moves:
                if (not isinstance(move, dict) or set(move) != {'labware', 'destination'}
                        or any(type(move[k]) is not str or not move[k] for k in move)
                        or move['labware'] not in labware):
                    raise ValueError('WORKSPACE_ROUTE_INVALID')
        return {'schema': 'culsma_run_workspace_v1', 'id': identity,
                'bindings': deepcopy(bindings), 'routes': deepcopy(routes)}
