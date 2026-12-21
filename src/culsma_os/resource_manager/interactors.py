from decimal import Decimal

from .models import ConsumableContract, ConsumableRequirement, StockBasis, SupplyEstimate, SupplyKind


class SupplyProjection:
    """Private to one preview. Never writes to stock or confirms a pickup or fill."""

    def __init__(self):
        self.racks: dict[str, SupplyEstimate] = {}

    def add_pickups(self, requirement: ConsumableRequirement, stock: dict) -> SupplyEstimate:
        name = requirement.resource_id
        prior = self.racks.get(name)
        if prior is not None:
            basis, initial = prior.basis, prior.initial
        elif stock.get('available_from_records') is not None:
            basis, initial = StockBasis.RECORDED, stock['available_from_records']
        elif stock.get('remaining_upper_bound') is not None:
            basis, initial = StockBasis.UPPER_BOUND, stock['remaining_upper_bound']
        else:
            basis, initial = StockBasis.UNKNOWN, None
        total = (prior.required if prior is not None else 0) + requirement.quantity
        item = SupplyEstimate(SupplyKind.PIPETTE_TIP, name, basis, initial, total)
        self.racks[name] = item
        return item

    @staticmethod
    def water(labware, well, initial, fills) -> SupplyEstimate:
        """Only new fills from this source are demand. Exclude water already on the plate."""
        def volume(value):
            if type(value) not in (int, float, Decimal):
                raise ValueError('SUPPLY_VOLUME_INVALID')
            amount = Decimal(str(value))
            if not amount.is_finite() or amount < 0:
                raise ValueError('SUPPLY_VOLUME_INVALID')
            return amount

        return SupplyEstimate(SupplyKind.COUNTERBALANCE_WATER, labware, StockBasis.DECLARED,
                              volume(initial), sum((volume(v) for v in fills), Decimal(0)), well)

    def counts(self):
        """Keep the original v1 integer map for existing clients."""
        return {name: item.quantities() for name, item in self.racks.items()}

    def estimates(self, water: SupplyEstimate | None = None):
        rows = [item.to_record() for item in self.racks.values()]
        if water is not None:
            rows.append(water.to_record())
        return rows


class InventoryUsageInteractor:
    def __init__(self, repository):
        self.repository = repository

    def source_imported(self, device_id, source):
        return self.repository.stock.source_imported(device_id, source)

    def finish_import(self, device_id, source):
        self.repository.stock.finish_import(device_id, source)

    def recorded(self, evidence, device_id):
        return self.repository.matches_consumables(evidence.evidence_id, device_id, evidence.mode,
                                                   ConsumableContract.from_receipt(evidence))

    def record(self, evidence, device_id):
        if evidence.mode not in ("simulation", "physical"):
            raise ValueError("STATION_USAGE_MODE_UNSUPPORTED")
        items = ConsumableContract.from_receipt(evidence)
        if items:
            self.repository.record_consumables(evidence.evidence_id, device_id, evidence.mode, items)

    def position_history(self, device_id, mode):
        return self.repository.position_history(device_id, mode)

    def known(self, device_id, excluded_evidence_ids=(), mode="simulation"):
        return self.repository.usage(device_id, excluded_evidence_ids, mode=mode)


class InventoryAccounting:
    """Stock arithmetic using supplied inventory data, without workstation objects."""

    def active_loads(self, records, mode):
        """Latest applied load per resource within one inventory scope, in ledger order."""
        return {row['resource_id']: row for row in records
                if row['status'] == 'applied' and row.get('mode', 'simulation') == mode}

    def capacities(self, configured, loads):
        values = dict(configured)
        for resource, load in loads.items():
            if resource in values:
                values[resource] = len(load['positions'])
        return values

    @staticmethod
    def replacement_baseline(counts, previous, used):
        """Reconcile the current load with cumulative accounting before replacing it."""
        if counts is None or counts.get('status') != 'recorded' or type(counts.get('known_consumed')) is not int:
            raise ValueError('SUPPLY_ACCOUNTING_UNAVAILABLE')
        consumed = counts.get('accounted_consumption', counts['known_consumed'])
        if consumed - previous != used:
            raise ValueError('SUPPLY_ACCOUNTING_MISMATCH')
        return consumed

    def usage_since_load(self, configured, totals, loads):
        """Keep inconsistent deltas visible for inspection and reconciliation."""
        return {resource: totals.get(resource, 0) - (loads[resource]['baseline'] if resource in loads else 0)
                for resource in configured}

    def consumption(self, configured, totals, loads):
        current = self.usage_since_load(configured, totals, loads)
        if any(value < 0 for value in current.values()):
            raise ValueError('SUPPLY_ACCOUNTING_STALE')
        return current

    def require(self, capacities, consumed, requirements):
        for item in ConsumableContract.projected(requirements):
            resource = item.resource_id
            if resource not in capacities or consumed.get(resource, 0) + item.quantity > capacities[resource]:
                raise ValueError('OS_CONSUMABLES_INSUFFICIENT')
