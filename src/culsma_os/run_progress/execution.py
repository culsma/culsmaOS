"""Bind optional live driver observations to the exact OS dispatch identity."""
import logging


class RunProgressExecution:
    def __init__(self, repository):
        self.repository = repository

    def execute_with_progress(self, port, plan, attempt_id, operation):
        identity = {'run_id': plan.context.run_id, 'attempt_id': attempt_id,
                    'effect_id': plan.effect_id, 'mode': str(plan.context.mode),
                    'step_id': plan.intent.step_id,
                    'operation_kind': plan.description.get('operation_kind', type(plan.intent).__name__)}
        observer = BoundExecutionProgress(self.repository, identity)
        observer.record_driver_observation({'state': 'dispatched', 'source': 'os_dispatch'})
        attach = getattr(port, 'observe_progress', None)
        try:
            if callable(attach):
                with attach(observer.record_driver_observation):
                    result = operation()
            else:
                result = operation()
            observer.record_driver_observation({'state': 'returned', 'source': 'driver_return',
                              'outcome': result.get('outcome', 'unknown')})
            return result
        except BaseException:
            observer.record_driver_observation({'state': 'interrupted', 'source': 'os_dispatch'})
            raise


class BoundExecutionProgress:
    def __init__(self, repository, identity):
        self.repository, self.identity = repository, identity
        self.latest = {}

    def record_driver_observation(self, observation):
        # A display outage must not turn a successfully executed move into a retry.
        try:
            allowed = {'state', 'source', 'outcome', 'current_steps', 'last_completed_step',
                       'action', 'action_state', 'reported_at', 'step_count', 'completed_count'}
            self.latest.update({k: v for k, v in observation.items() if k in allowed})
            self.repository.save_latest_observation(self.identity['run_id'], {**self.latest, **self.identity})
        except Exception:
            logging.getLogger(__name__).exception('Could not retain execution progress')
