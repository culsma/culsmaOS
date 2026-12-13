"""Instrument-specific fields and posting requirements for the journal."""
from .magnet.receipts import MagneticReleaseReceipt
from .plate_transport.receipts import MovementReceipt


class InstrumentReceipts:
    def __init__(self, handlers=(MovementReceipt, MagneticReleaseReceipt)):
        self.handlers = {handler.operation_kind: handler for handler in handlers}

    def batch_fields(self, description):
        handler = self.handlers.get(description['operation_kind'])
        return handler.batch_fields(description) if handler else {}

    def requires_posting(self, attempt):
        kind = attempt.context.get('description', {}).get('operation_kind')
        handler = self.handlers.get(kind)
        return handler is not None and handler.requires_posting
