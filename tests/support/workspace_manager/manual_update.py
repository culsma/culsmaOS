"""Local resident fixture with observable stock restoration; no hardware backend."""
from dataclasses import replace
from tests.support.common import FakeSessionFactory, FakeDevicePort


class ManualStockPort(FakeDevicePort):
    def __init__(self):
        super().__init__()
        self.loaded = list(map(str, range(1, 97)))

    def restore_supply_loads(self, loads):
        self.loaded = loads['tips']['positions']

    def restore_consumables(self, counts):
        self.remaining = len(self.loaded) - counts.get('tips', 0)


class ManualStockFactory(FakeSessionFactory):
    def build(self, context):
        _, snapshot, *rest = super().build(context)
        port = ManualStockPort()
        self.ports[-1] = port
        return port, replace(snapshot, consumable_positions={'tips': list(map(str, range(1, 97)))}), *rest
