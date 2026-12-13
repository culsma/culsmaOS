class InventoryUsageInteractor:
    def __init__(self, repository):
        self.repository = repository

    def source_imported(self, device_id, source):
        return self.repository.stock.source_imported(device_id, source)

    def finish_import(self, device_id, source):
        self.repository.stock.finish_import(device_id, source)

    def recorded(self, evidence, device_id):
        return self.repository.matches_usage(evidence.evidence_id, device_id, evidence.consumed_resources,
                                             evidence.mode, evidence.payload.get('consumable_positions'))

    def record(self, evidence, device_id):
        if evidence.mode not in ("simulation", "physical"):
            raise ValueError("STATION_USAGE_MODE_UNSUPPORTED")
        if any(not isinstance(k, str) or type(v) is not int or v < 0 for k, v in evidence.consumed_resources.items()):
            raise ValueError("STATION_USAGE_INVALID")
        if evidence.consumed_resources:
            positions = evidence.payload.get('consumable_positions', {})
            if (not isinstance(positions, dict) or any(
                    key not in evidence.consumed_resources or not isinstance(values, list)
                    or len(values) != evidence.consumed_resources[key]
                    or any(not isinstance(p, str) or not p for p in values)
                    or len(set(values)) != len(values) for key, values in positions.items())):
                raise ValueError('STATION_USAGE_POSITIONS_INVALID')
            self.repository.record_usage(evidence.evidence_id, device_id, evidence.consumed_resources,
                                         mode=evidence.mode, positions=positions)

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
        if not isinstance(requirements, dict):
            raise ValueError('OS_RESOURCE_REQUIREMENTS_INVALID')
        for resource, amount in requirements.items():
            if not isinstance(resource, str) or type(amount) is not int or amount < 0:
                raise ValueError('OS_RESOURCE_REQUIREMENTS_INVALID')
            if resource not in capacities or consumed.get(resource, 0) + amount > capacities[resource]:
                raise ValueError('OS_CONSUMABLES_INSUFFICIENT')
