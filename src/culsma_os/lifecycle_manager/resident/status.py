class ResidentStatus:
    def __init__(self, poll_interval=0.05):
        from threading import Event, RLock
        if poll_interval <= 0:
            raise ValueError('HOST_POLL_INTERVAL_INVALID')
        self.poll_interval = poll_interval
        self.stop_requested = Event()
        self.lock = RLock()
        self.ready = False
        self.error = None
        self.blocked_run = None
        self.blocked_reason = None
        self.rebuild_requested = Event()
        self.rebuild_id = None
        self.activation_pending = False
        self.cleanup_failed = False
        self.device_snapshot = None

    def request_rebuild(self, request_id):
        with self.lock:
            if self.rebuild_requested.is_set():
                raise ValueError('HOST_RECONFIGURING')
            self.ready = False
            self.error = None
            self.rebuild_id = request_id
            self.activation_pending = True
            self.cleanup_failed = False
            self.rebuild_requested.set()

    def worker_should_stop(self):
        return self.stop_requested.is_set() or self.rebuild_requested.is_set()

    def mark_ready(self, device_snapshot=None):
        with self.lock:
            self.device_snapshot = device_snapshot
            self.ready = True

    def current_device(self):
        """Expose the worker's immutable description only after activation commits."""
        with self.lock:
            if self.ready and not self.activation_pending:
                return self.device_snapshot
            return None

    def mark_failed(self, error):
        with self.lock:
            self.error = str(error) or type(error).__name__

    def note_blocked(self, run_id, reason):
        with self.lock:
            self.blocked_run, self.blocked_reason = run_id, reason

    def request_stop(self):
        self.stop_requested.set()

    def require_admission(self):
        with self.lock:
            if self.stop_requested.is_set():
                raise ValueError('HOST_STOPPING')
            if self.rebuild_requested.is_set() or self.activation_pending:
                raise ValueError('HOST_RECONFIGURING')
            if self.error:
                raise ValueError('HOST_WORKER_FAILED')
            if not self.ready:
                raise ValueError('HOST_NOT_READY')

    def snapshot(self):
        with self.lock:
            return {'status': 'failed' if self.error else 'stopping' if self.stop_requested.is_set() else 'reconfiguring' if self.rebuild_requested.is_set() or self.activation_pending else 'ready' if self.ready else 'starting',
                    'worker_error': self.error, 'blocked_run': self.blocked_run, 'blocked_reason': self.blocked_reason}
