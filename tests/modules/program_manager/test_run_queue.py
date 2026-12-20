"""Queue decisions use small records, without a compiler, resident or device."""

from dataclasses import replace
import sqlite3

import pytest

from culsma_os.program_manager.models import QueueSubmission
from culsma_os.lifecycle_manager.run.context import RunRecord
from culsma_os.program_manager.repositories.queue import SqliteRunQueueRepository
from culsma_os.lifecycle_manager.run.repository import SqliteTaskRepository


@pytest.fixture
def queue_store():
    connection = sqlite3.connect(':memory:')
    tasks = SqliteTaskRepository(connection)
    queue = SqliteRunQueueRepository(connection)
    for run_id in ('first', 'second', 'third'):
        tasks.save(RunRecord(run_id, 'ready', '{}'), queue_submission=QueueSubmission(
            'submit-' + run_id, 'fingerprint-' + run_id, run_id + '.culs'))
    try:
        yield tasks, queue
    finally:
        connection.close()


def test_queue_orders_submissions_and_resolves_their_identity(queue_store):
    _, queue = queue_store
    assert [entry.run_id for entry in queue.entries()] == ['first', 'second', 'third']
    assert queue.head().run_id == 'first'
    assert queue.submission('submit-second').source == 'second.culs'
    assert queue.submission('missing') is None
    assert queue.contains('second') and not queue.contains('missing')


@pytest.mark.parametrize('status', ['ready', 'waiting', 'paused', 'needs_reconciliation'])
def test_unfinished_head_keeps_successors_queued(queue_store, status):
    tasks, queue = queue_store
    tasks.save(replace(tasks.get('first'), status=status))
    assert queue.head().run_id == 'first'


@pytest.mark.parametrize('status', ['completed', 'failed', 'cancelled'])
def test_terminal_head_requires_finalization_before_advancing(queue_store, status):
    tasks, queue = queue_store
    tasks.save(replace(tasks.get('first'), status=status))
    assert queue.head().run_id == 'first'
    tasks.save(replace(tasks.get('first'), body_outcome=status))
    assert queue.head().run_id == 'second'
    for run_id in ('second', 'third'):
        tasks.save(replace(tasks.get(run_id), status='completed', body_outcome='completed'))
    assert queue.head() is None


def test_control_retries_are_idempotent_but_conflicting_requests_reject(queue_store):
    _, queue = queue_store
    first = queue.add_control('control', 'first', 'pause')
    assert queue.add_control('control', 'first', 'pause') == first
    assert len(queue.pending_controls('first')) == 1
    for run_id, action in [('second', 'pause'), ('first', 'cancel')]:
        with pytest.raises(ValueError, match='HOST_CONTROL_ID_CONFLICT'):
            queue.add_control('control', run_id, action)
    queue.settle_control('control')
    assert queue.control('control')['status'] == 'applied'
    queue.settle_control('control', error='late retry')
    assert queue.control('control')['status'] == 'applied'
    assert queue.pending_controls() == ()


def test_rejected_control_is_retained_and_not_retried(queue_store):
    _, queue = queue_store
    queue.add_control('bad', 'first', 'resume')
    queue.settle_control('bad', error='not paused')
    receipt = queue.add_control('bad', 'first', 'resume')
    assert receipt['status'] == 'rejected' and receipt['error'] == 'not paused'
    assert queue.pending_controls() == ()
