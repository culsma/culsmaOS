from uuid import uuid4
from culsma_os.program_manager.models import RunRequest
from .context import SemanticHostPort
from culsma_os.lifecycle_manager.run.repository import TaskRepository


class RunSubmission:
    def __init__(self, repository: TaskRepository, preparation, state):
        self.repository, self.preparation, self.state = repository, preparation, state
        self.setup = None

    def submit(self, request: RunRequest, queue_submission=None, *, setup_required=False) -> str:
        run_id = str(uuid4())
        checkpoint = self.prepare_checkpoint(request, run_id)
        return self.admit_checkpoint(run_id, checkpoint, queue_submission, request.setup_preferences,
                                     setup_required=setup_required)

    def prepare_checkpoint(self, request, run_id):
        return self.preparation.prepare(request, run_id)

    def submit_simulation_continuation(self, run_id, checkpoint, station):
        return self.admit_checkpoint(run_id, checkpoint, simulation_station=station)

    def admit_checkpoint(self, run_id, checkpoint, queue_submission=None, setup_preferences=None, *, simulation_station=None, setup_required=False):
        available = self.setup is not None and self.setup.enabled()
        required = setup_required or available
        self.state.create_run(run_id, checkpoint, queue_submission, setup_required=required,
            simulation_station=simulation_station)
        if available:
            try:
                self.setup.plan(run_id, setup_preferences)
            except ValueError as error:
                # Persist a blocked preparation, never a ready run without a valid plan.
                self.state.record_setup_error(run_id, error)
        return run_id

    def get(self, run_id):
        return self.state.get(run_id)

    def unfinished(self):
        return tuple(self.state.get(record.run_id) for record in self.repository.unfinished())

    def pause_dispatch(self, run_id):
        return self.state.pause_dispatch(run_id)

    def resume_dispatch(self, run_id):
        return self.state.resume_dispatch(run_id)

    def request_cancel(self, run_id):
        return self.state.request_cancel(run_id)

    def note_blocked(self, run_id, reason):
        return self.state.note_blocked(run_id, reason)

    def pending_events(self):
        return self.repository.pending_events()

    def mark_published(self, event_id):
        self.repository.mark_published(event_id)


class InitialCheckpoint:

    def __init__(self, host: SemanticHostPort, catalog=None, checkpoints=None):
        self.host, self.catalog, self.checkpoints = host, catalog, checkpoints

    def prepare(self, request: RunRequest, run_id: str) -> str:
        errors = [d for d in request.plan.diagnostics if d.severity == "error"]
        if errors:
            raise ValueError("PROGRAM_DIAGNOSTICS_REJECTED")
        workspace = self.catalog.resolve(request.plan) if self.catalog is not None else None
        if request.workflow_simulation is None:
            checkpoint = self.host.create(request.plan, request.state, run_id)
        else:
            checkpoint = self.host.create(request.plan, request.state, run_id,
                                          workflow_simulation=request.workflow_simulation)
        return self.checkpoints.attach(checkpoint, workspace) if workspace is not None else checkpoint
