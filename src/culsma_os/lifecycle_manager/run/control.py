"""Control one saved run. Only resume needs an execution session."""
from contextlib import nullcontext


class RunController:
    def __init__(self, applications, ownership=None):
        self.applications = applications
        self.ownership = ownership

    def execute(self, request):
        lease = (self.ownership.embedded(request.context)
                 if self.ownership and request.action != 'status' else nullcontext())
        with lease:
            return self.execute_owned(request)

    def execute_owned(self, request):
        if request.action not in {"resume", "pause", "cancel", "status"}:
            raise ValueError("RUN_CONTROL_ACTION_INVALID")
        context = self.applications.saved_run_context(request.context)
        if request.action == "resume":
            return self.resume(context, request.run_id).build_summary()
        with self.applications.open_run_transitions(context) as runs:
            if request.action == "pause":
                return runs.pause_dispatch(request.run_id).build_summary()
            if request.action == "cancel":
                return runs.request_cancel(request.run_id).build_summary()
            return runs.get(request.run_id).build_summary()

    def resume(self, context, run_id):
        app = self.applications.build(context)
        try:
            app.client.take_over_run(run_id)
            app.client.start()
            if app.client.get_run(run_id).status not in {"completed", "cancelled"}:
                app.client.resume_run(run_id)
            return app.client.run_until_settled(run_id)
        finally:
            app.close()
