"""Read the loaded device layout without opening a device session."""
from culsma_os.driver_framework.models import ConfiguredLayoutReadPort


class ConfiguredLayoutInteractor:
    """Inspect the current host configuration through an offline driver read port."""
    def __init__(self, reader: ConfiguredLayoutReadPort | None, configuration, context):
        self.reader, self.configuration, self.context = reader, configuration, context
        self.cached = None
        self.cached_identity = None

    def execute(self):
        from copy import deepcopy
        import json
        self.configuration.verify(self.context)
        identity = self.configuration.fingerprint
        base = {'schema': 'culsma_configured_layout_v1', 'configuration_fingerprint': identity,
                'driver': self.context.driver_name, 'source': 'active_host_configuration',
                'hardware_observed': False}
        if self.reader is None:
            return {**base, 'status': 'unsupported', 'layout': None}
        if self.cached is None or self.cached_identity != identity:
            layout = self.reader.execute(self.context.config_path)
            if (not isinstance(layout, dict) or set(layout) != {'definition', 'configuration'}
                    or not isinstance(layout['definition'], dict) or not isinstance(layout['configuration'], dict)
                    or layout['definition'].get('schema') not in {'culsma_layout_v1', 'culsma_layout_instances_v1'}
                    or len(json.dumps(layout, allow_nan=False).encode()) > 1500000):
                raise ValueError('CONFIGURED_LAYOUT_RESPONSE_INVALID')
            self.configuration.verify(self.context)
            self.cached = deepcopy(layout)
            self.cached_identity = identity
        return {**base, 'status': 'available', 'layout': deepcopy(self.cached)}
