class HostOwnership:
    def __init__(self, lease_factory):
        self.lease_factory = lease_factory

    def embedded(self, context):
        from contextlib import contextmanager
        @contextmanager
        def guard():
            lease = self.lease_factory.build(context)
            lease.acquire()
            try:
                yield
            finally:
                lease.close()
        return guard()


class HostLeasePaths:
    def resolve(self, context, socket_path=None):
        from pathlib import Path
        from culsma_os.system.state.storage import StationPathInteractor
        paths = [Path(str(context.database_path.resolve()) + '.host.lock'),
                 StationPathInteractor().host_lock_path(context)]
        if socket_path is not None:
            paths.append(Path(str(socket_path.resolve()) + '.host.lock'))
        return tuple(paths)
