from ..models import RunRequest


class OSRunHostInteractor:

    def __init__(self, tasks, lifecycle, execution, material, connections, gateway, report):
        self.tasks = tasks
        self.lifecycle = lifecycle
        self.execution = execution
        self.material = material
        self.connections = connections
        self.gateway = gateway
        self.report = report

    def execute(self, plan, state):
        self.lifecycle.start_and_reconcile()
        run_id = self.tasks.submit(RunRequest(plan, state))
        self.lifecycle.run_until_settled(run_id)
        return self.result(run_id)

    def result(self, run_id):
        return self.report.build(self.tasks.get(run_id))

    def close(self):
        try:
            self.lifecycle.stop_and_reconcile()
            self.gateway.close()
        finally:
            if self.lifecycle.reservations is not None:
                self.lifecycle.reservations.close()
            for connection in self.connections:
                connection.close()
