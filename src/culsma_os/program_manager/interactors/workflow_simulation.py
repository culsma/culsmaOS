"""Select internal providers before admission and replay their frozen results."""
from culsma.driver.interface import DriverResult, ExecutionStatus
from culsma.pipeline.plan_nodes import PlanStepTree
from copy import deepcopy


class WorkflowSimulationInteractor:
    def __init__(self, simulator):
        self.simulator = simulator

    def plan(self, program, enabled):
        routes = {}
        if enabled:
            for protocol in program.plans:
                for step in PlanStepTree.leaves(protocol.steps):
                    route = self.simulator.plan_step(step)
                    if route is not None:
                        routes[step.step_id] = route
        return routes

    @staticmethod
    def routes(data):
        return data.get("workflow_simulation", {}).get("routes", {})

    @staticmethod
    def build_report(workflow, observations):
        if workflow is None:
            return None
        completed = {row.get("step_id") for row in observations.values()
                     if isinstance(row, dict) and row.get("driver_payload", {}).get("synthetic") is True}
        return {"revision": workflow["revision"], "driver": workflow["driver"], "steps": [
            ({**route, "status": "completed"} if step_id in completed else
             {**{key: value for key, value in route.items() if key != "result"}, "status": "planned"})
            for step_id, route in workflow["routes"].items()]}

    @classmethod
    def execute_step(cls, data, step, *, projection=False):
        route = cls.routes(data).get(step.step_id)
        if step.op == "img" and route is not None and route["operation"] == "img":
            status = ExecutionStatus.PROJECTED if projection else ExecutionStatus.COMPLETED
            return DriverResult.from_status(status, "OS_SYNTHETIC_READOUT", {
                "provider": route["provider"], "synthetic": True,
                "mode": "simulation", "result": deepcopy(route["result"])})
        return None
