"""Translate a counterplate fill into ordinary pipetting operations."""
from culsma_os.driver_framework.models import BatchOperation, MaterialExpectation
from culsma_os.device_manager.instruments.pipetting.models import TransferAliquot, TransferIntent
from culsma_os.device_manager.layout.models import ResolvedContainerRef, SpaceBinding


class CounterbalanceTransferPreparation:
    @staticmethod
    def prepare_fill_transfers(parent, spin, layout, ledger, fills):
        resources = ledger.resources
        plate = resources['plate']
        source = resources['water_source']
        water = ResolvedContainerRef('counterbalance/source')
        bindings = list(layout.bindings)
        if any(b.labware == plate or (b.labware, b.well) == (source['labware'], source['well']) or b.reference.container_id.startswith('counterbalance/') for b in bindings):
            raise ValueError('COUNTERBALANCE_RESOURCE_OVERLAP')
        geometry = resources.get('source_geometry')
        carrier = (source['labware'], 'counterbalance', source['well'], tuple(geometry), source['labware']) if geometry else ()
        bindings.append(SpaceBinding(water, source['labware'], source['well'], resources['source_capacity_uL'],
                                     water.container_id, *carrier))
        refs = {}
        for well in sorted(set(fills) | set(ledger.counter_wells) | {next(iter(resources['well_capacities_uL']))}):
            ref = ResolvedContainerRef(f'counterbalance/{plate}/{well}')
            refs[well] = ref
            bindings.append(SpaceBinding(ref, plate, well, resources['well_capacities_uL'][well], ref.container_id,
                                         plate, 'counterbalance', well, tuple(resources['geometry'] or ()), plate))
        operations = []
        for well, volume in fills.items():
            suffix = '/balance-fill/' + well
            intent = TransferIntent(spin.step_id + suffix, refs[well], (TransferAliquot(water, volume),))
            expected = (MaterialExpectation(water, ledger.remaining_water), MaterialExpectation(refs[well], ledger.counter_wells.get(well, 0)))
            operations.append(BatchOperation(parent + '/' + spin.step_id + suffix, intent, tuple(bindings),
                {'counterbalance_fill': {'source': dict(source), 'plate': plate, 'well': well, 'volume_uL': volume,
                                          'source_before_uL': ledger.remaining_water,
                                          'well_before_uL': ledger.counter_wells.get(well, 0)}},
                expected_material=expected))
            ledger.project_planned_fill(well, volume)
        return operations, tuple(bindings)
