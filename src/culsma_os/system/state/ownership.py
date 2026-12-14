"""One owner for a workstation fact, from intent through recovery and inspection."""
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class StateScope:
    """Identity of one persistent system within an installation."""
    station_id: str
    simulator: str | None

    @property
    def system_id(self):
        # A change of address, device configuration or run must not change this key.
        return json.dumps([self.station_id, self.simulator], separators=(',', ':'))

    @property
    def environment(self):
        return 'station' if self.simulator is None else 'simulation:' + self.simulator

    @property
    def partition(self):
        # The default partition keeps the installed physical data in place.
        return '' if self.simulator is None else self.system_id

    @property
    def history_environments(self):
        # Unattributed pre-upgrade history still requires a placement check.
        return ('', self.environment)

    def owner(self, device):
        # Device, mode and run identity already live on the immutable attempt.
        return {'station_id': self.station_id, 'simulator': self.simulator,
                'scope': device.simulation_scope if device.mode == 'simulation' else 'station'}

    def owns(self, attempt, device, *, legacy=None):
        if (attempt.context.get('device_id') != device.device_id or attempt.mode != device.mode):
            return False
        if 'state_owner' in attempt.context:
            return attempt.context['state_owner'] == self.owner(device)
        # An old run database is not proof of ownership. Use durable station
        # reservations for old attempts when admitting them into a writable ledger.
        if self.simulator is not None:
            return False
        return legacy is not None and legacy(attempt)

    @staticmethod
    def import_source(device, path):
        # A legacy, unnamed simulator shares a database with physical mode.
        # Its first import must not mark the physical receipts as imported.
        return f'{device.mode}:{path}'

    def selector(self, device, occupancy):
        from functools import partial
        return partial(self.owns, device=device, legacy=partial(self.reserved, occupancy))

    def reserved(self, occupancy, attempt):
        reservation = occupancy.get(attempt.run_id)
        return reservation is not None and reservation.station_id == self.station_id

    @staticmethod
    def matches_record(record, device_id, mode):
        return (record is not None and record['device_id'] == device_id
                and record.get('mode', 'simulation') == mode)

    @classmethod
    def matches_update(cls, record, device):
        return (device is not None and cls.matches_record(record, device.device_id, device.mode)
                and ('resource_id' not in record or cls.station_stock(device)))

    @staticmethod
    def station_stock(device):
        return (getattr(device, 'mode', 'simulation') != 'simulation'
                or getattr(device, 'simulation_scope', 'station') == 'station')

    @staticmethod
    def stock_uncertain(current):
        # A legacy position with no reliable location is not an outstanding
        # operation on a rack. Real moves, unknown operations and locks still matter.
        return bool(current['unresolved_operations'] or current['positions']['unconfirmed_move'])
