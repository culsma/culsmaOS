from math import isfinite


class CounterbalanceLedger:
    """One projection per run preview or batch build. No writes to the experimental ledger."""
    def __init__(self, resources):
        self.resources = resources
        self.remaining_water = resources['water_source']['volume_uL']
        self.plates = {resources['plate']: resources, **resources.get('alternative_plates', {})}
        self.wells_by_plate = {name: dict(plate['initial_wells_uL']) for name, plate in self.plates.items()}
        self.counter_wells = self.wells_by_plate[resources['plate']]

    def use_confirmed_plate(self, name):
        self.resources = self.plates[name]
        self.counter_wells = self.wells_by_plate[name]

    def project_planned_fill(self, well, volume):
        if not isfinite(volume) or not 0 < volume <= self.remaining_water:
            raise ValueError('COUNTERBALANCE_SOURCE_INSUFFICIENT')
        final = self.counter_wells.get(well, 0) + volume
        if final > self.resources['well_capacities_uL'][well]:
            raise ValueError('COUNTERBALANCE_WELL_CAPACITY_EXCEEDED')
        self.counter_wells[well] = final
        self.remaining_water -= volume

    @classmethod
    def restore_confirmed_fills(cls, resources, run_id, journal):
        """Rebuild only this run's auxiliary water balance from unique child receipts."""
        ledger = cls(resources)
        fills = {}
        for attempt in journal.attempts_for_run(run_id):
            description = attempt.context['description']
            identity = description.get('fill_effect_id')
            if not identity:
                continue
            receipt = journal.find_evidence(attempt.effect_id)
            if (receipt is None or receipt.outcome != 'completed' or receipt.run_id != run_id
                    or receipt.attempt_id != attempt.attempt_id or receipt.mode != attempt.mode):
                raise ValueError('COUNTERBALANCE_FILL_RECEIPT_UNCONFIRMED')
            fill = description['counterbalance_fill']
            if fill['source'] != resources['water_source'] or fill['plate'] not in ledger.plates:
                raise ValueError('COUNTERBALANCE_FILL_RESOURCE_MISMATCH')
            if identity in fills and fills[identity] != (receipt.evidence_id, fill):
                raise ValueError('COUNTERBALANCE_FILL_RECEIPT_CONFLICT')
            fills[identity] = receipt.evidence_id, fill
        # The remaining source volume decreases strictly after each confirmed fill.
        for _, fill in sorted(fills.values(), key=lambda item: -item[1]['source_before_uL']):
            ledger.use_confirmed_plate(fill['plate'])
            well = fill['well']
            if (fill['source_before_uL'] != ledger.remaining_water
                    or fill['well_before_uL'] != ledger.counter_wells.get(well, 0)):
                raise ValueError('COUNTERBALANCE_FILL_BASELINE_MISMATCH')
            ledger.project_planned_fill(well, fill['volume_uL'])
        return ledger
