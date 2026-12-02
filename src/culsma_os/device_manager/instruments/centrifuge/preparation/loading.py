"""Bind the auxiliary water and counterplate during normal station loading."""
from math import isfinite


class CounterbalanceLoading:
    @staticmethod
    def resolve_loading_resources(request, locations):
        if not isinstance(request, dict):
            raise ValueError('COUNTERBALANCE_LOADING_INVALID')
        primary = dict(request)
        alternatives = primary.pop('alternative_plates', [])
        if not isinstance(alternatives, list):
            raise ValueError('COUNTERBALANCE_LOADING_INVALID')
        resources = CounterbalanceLoading.resolve_plate_and_water(primary, locations)
        candidates = {}
        for candidate in alternatives:
            if not isinstance(candidate, dict) or set(candidate) != {'plate', 'initial_wells_uL'}:
                raise ValueError('COUNTERBALANCE_LOADING_INVALID')
            extra = CounterbalanceLoading.resolve_plate_and_water(
                {**candidate, 'water_source': primary['water_source']}, locations)
            name = extra['plate']
            if name == resources['plate'] or name in candidates:
                raise ValueError('COUNTERBALANCE_PLATE_DUPLICATE')
            candidates[name] = extra
        if candidates:
            resources['alternative_plates'] = candidates
        return resources

    @staticmethod
    def resolve_plate_and_water(request, locations):
        if not isinstance(request, dict) or set(request) != {'plate', 'water_source', 'initial_wells_uL'}:
            raise ValueError('COUNTERBALANCE_LOADING_INVALID')
        source = request['water_source']
        plate = request['plate']
        wells = request['initial_wells_uL']
        if (not isinstance(plate, str) or not plate or not isinstance(wells, dict)
                or not isinstance(source, dict) or set(source) != {'labware', 'well', 'volume_uL'}
                or not all(isinstance(source[k], str) for k in ('labware', 'well'))
                or source['labware'] == plate):
            raise ValueError('COUNTERBALANCE_LOADING_INVALID')
        available = [p for p in locations if p.get('available', True)]
        plate_sites = {p['well']: p for p in available if p['labware'] == plate and 'well' in p['kinds']}
        reservoir = next((p for p in available if (p['labware'], p['well']) == (source['labware'], source['well'])), None)
        if not plate_sites or not wells.keys() <= plate_sites.keys() or reservoir is None:
            raise ValueError('COUNTERBALANCE_LOCATION_UNAVAILABLE')
        for volume, capacity in [(v, plate_sites[k]['capacity_uL']) for k,v in wells.items()] + [(source['volume_uL'], reservoir['capacity_uL'])]:
            if type(volume) not in (int, float) or not isfinite(volume) or not 0 <= volume <= capacity:
                raise ValueError('COUNTERBALANCE_LOADING_VOLUME_INVALID')
        return {'plate': plate, 'water_source': dict(source), 'initial_wells_uL': dict(wells),
                'source_capacity_uL': reservoir['capacity_uL'],
                'source_geometry': reservoir.get('geometry') if 'well' in reservoir['kinds'] else None,
                'placement': {row['labware']: {key: row.get(key, {} if key != 'model' else None) for key in ('model', 'placement', 'display')}
                              for row in (reservoir, next(iter(plate_sites.values()))) },
                'labware_models': {p['labware']: p['model'] for p in available if p.get('model')},
                'well_capacities_uL': {k: v['capacity_uL'] for k,v in plate_sites.items()},
                'geometry': plate_sites[next(iter(plate_sites))].get('geometry')}

    @staticmethod
    def describe_auxiliary_loadout(resources):
        source = resources['water_source']
        plates = [resources, *resources.get('alternative_plates', {}).values()]
        return [*(CounterbalanceLoading.describe_counterplate(item) for item in plates),
                {'labware': source['labware'], **resources['placement'][source['labware']],
                 'instruction': 'Load water for centrifuge balancing.',
                 'containers': [CounterbalanceLoading.describe_water_well(source['well'], source['volume_uL'])]}]

    @staticmethod
    def describe_counterplate(resources):
        plate = resources['plate']
        initial = resources['initial_wells_uL'] or {next(iter(resources['well_capacities_uL'])): 0}
        return {'labware': plate, **resources['placement'][plate],
             'instruction': 'Confirm matching plate, lid, adapter and orientation on both sides. '
                            'Verify the listed water volumes and confirm all other wells are empty.',
             'containers': [CounterbalanceLoading.describe_water_well(well, volume)
                            for well, volume in initial.items()]}

    @staticmethod
    def describe_water_well(well, volume):
        contents = {'WATER': {'dimension': 'volume', 'unit': 'uL', 'value': volume}} if volume else {}
        return {'name': 'Counterbalance water', 'well': well, 'volume_uL': volume, 'contents': contents}
