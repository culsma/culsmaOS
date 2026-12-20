"""Build authentic semantic inputs without starting an OS or vendor backend."""
from culsma.runtime.state import init_state
from culsma_os.lifecycle_manager.run.language import LanguageExecution
from tests.support.program_manager.hosted_semantics import HostedRuntimeFixture
from tests.support.transfer_engine.transfer_matrix import TransferMatrixFixture


def pending_before_operation(directory, source, operation, occurrence=1):
    plan = TransferMatrixFixture().compile(source, directory)
    host = LanguageExecution()
    checkpoint = host.create(plan, init_state(plan), 'direct-intent')
    while True:
        checkpoint = host.prepare_next_action(checkpoint)
        pending = host.get_pending_action(checkpoint)
        if pending is None:
            raise AssertionError(f'No pending {operation} occurrence {occurrence}')
        if pending.prepared.runtime_step.op == operation:
            occurrence -= 1
            if occurrence == 0:
                return pending
        checkpoint = host.resume(checkpoint, HostedRuntimeFixture().resolution(host, pending))
