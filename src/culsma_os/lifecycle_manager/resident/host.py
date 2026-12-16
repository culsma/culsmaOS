from ..repository import HostLeaseRepository


class ResidentHost:
    """Own the resident lifetime; adapters never decide run admission or recovery."""
    def __init__(self, settings, status, lease: HostLeaseRepository, commands, listener, worker_factory, configuration, command_factory=None):
        self.settings, self.status, self.lease = settings, status, lease
        self.commands, self.listener, self.worker_factory = commands, listener, worker_factory
        self.configuration, self.command_factory = configuration, command_factory
        self.previous_settings = None

    def request_stop(self, *args):
        self.status.request_stop()

    def serve(self):
        from threading import Thread
        worker = None
        try:
            self.lease.acquire()
            self.configuration.bind(self.settings.context)
            self.listener.open()
            worker = Thread(target=self.execute_worker, name='culsma-os-execution', daemon=False)
            worker.start()
            while not self.status.stop_requested.is_set() or worker.is_alive():
                if (self.configuration.in_flight and self.status.error and not worker.is_alive()
                        and not self.status.stop_requested.is_set()):
                    if self.restore_previous_configuration():
                        worker = Thread(target=self.execute_worker, name='culsma-os-execution', daemon=False)
                        worker.start()
                if self.status.rebuild_requested.is_set() and not worker.is_alive() and not self.status.stop_requested.is_set():
                    if self.rebuild_worker():
                        worker = Thread(target=self.execute_worker,name='culsma-os-execution',daemon=False)
                        worker.start()
                self.configuration.observe(self.status)
                self.listener.handle_one()
        except KeyboardInterrupt:
            self.request_stop()
        finally:
            self.request_stop()
            if worker is not None:
                worker.join()
            self.listener.close()
            self.commands.close()
            self.configuration.close()
            self.lease.close()

    def rebuild_worker(self):
        from dataclasses import replace
        request_id = self.status.rebuild_id
        if self.status.snapshot()['worker_error']:
            self.configuration.fail_rebuild(request_id)
            self.status.rebuild_requested.clear()
            self.status.activation_pending = False
            return False
        try:
            self.previous_settings = self.settings
            context = self.configuration.apply(request_id,self.settings.context)
            self.settings = replace(self.settings,context=context)
            commands = self.command_factory.build(context,self.status,self.configuration)
        except Exception as error:
            self.status.rebuild_requested.clear()
            self.status.mark_failed(error)
            return self.restore_previous_configuration()
        self.commands.close()
        self.commands, self.listener.commands = commands, commands
        self.status.rebuild_requested.clear()
        return True

    def restore_previous_configuration(self):
        """A failed candidate never becomes the durable startup configuration."""
        request_id = self.configuration.in_flight or self.status.rebuild_id
        self.configuration.fail_rebuild(request_id)
        self.status.activation_pending = False
        if self.previous_settings is None or self.status.cleanup_failed:
            return False
        self.commands.close()
        self.settings = self.previous_settings
        self.previous_settings = None
        self.commands = self.command_factory.build(self.settings.context, self.status, self.configuration)
        self.listener.commands = self.commands
        self.status.error = None
        self.status.ready = False
        return True

    def execute_worker(self):
        try:
            self.configuration.verify(self.settings.context)
            self.worker_factory.build(self.settings.context, self.status).run()
        except BaseException as error:
            self.status.mark_failed(error)
