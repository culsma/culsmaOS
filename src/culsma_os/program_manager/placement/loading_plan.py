"""Allocate compatible locations and produce a loading checklist."""
from copy import deepcopy
from math import isfinite
from culsma.domains.labware import PlateGeometry
from .models import WorkspacePlanningError


class WorkspacePlanningInteractor:
    """Deterministic allocation over driver-declared locations; never invent hardware."""
    def validate_catalogue(self, catalogue):
        if not isinstance(catalogue, dict) or catalogue.get('schema') != 'culsma_workspace_catalogue_v1':
            raise ValueError('SETUP_CATALOGUE_UNSUPPORTED')
        locations = catalogue.get('locations')
        if not isinstance(locations, list) or not locations or len(locations) > 4096:
            raise ValueError('SETUP_CATALOGUE_INVALID')
        seen = set()
        for item in locations:
            if (not isinstance(item, dict) or any(type(item.get(k)) is not str or not item[k] for k in ('labware', 'well'))
                    or type(item.get('capacity_uL')) not in (int, float)
                    or not isfinite(item['capacity_uL']) or item['capacity_uL'] <= 0
                    or not isinstance(item.get('kinds'), list) or not item['kinds']
                    or set(item['kinds']) - {'tube', 'well'}
                    or ('occupancy_group' in item and (type(item['occupancy_group']) is not str
                        or not item['occupancy_group']))):
                raise ValueError('SETUP_CATALOGUE_INVALID')
            key = item['labware'], item['well']
            if key in seen:
                raise ValueError('SETUP_LOCATION_DUPLICATE')
            seen.add(key)
        return deepcopy(locations)

    def compatible(self, demand, location):
        if location.get('available', True) is not True:
            return False
        # A generic language container imposes no tube/plate shape requirement.
        # Candidates still come exclusively from driver-declared liquid locations.
        if demand['kind'] != 'container' and demand['kind'] not in location['kinds']:
            return False
        if max(demand['capacity_uL'], demand.get('initial_volume_uL', 0)) > location['capacity_uL']:
            return False
        if 'processing_labware' in demand and location['labware'] not in demand['processing_labware']:
            return False
        if demand.get('carrier') is not None:
            if demand.get('geometry') is None:
                try:
                    PlateGeometry(*location['geometry']).validate_position(demand['well'])
                except (KeyError, TypeError, ValueError):
                    return False
                return True
            return (location.get('geometry') == demand['geometry'])
        return True

    def plan(self, demands, catalogue, preferences=None):
        locations = self.validate_catalogue(catalogue)
        order = {(p['labware'], p['well']): n for n, p in enumerate(locations)}
        preferences = {} if preferences is None else deepcopy(preferences)
        auxiliary = None
        if isinstance(preferences, dict) and 'counterbalance' in preferences:
            from culsma_os.device_manager.instruments.centrifuge.preparation.loading import CounterbalanceLoading
            auxiliary = CounterbalanceLoading.resolve_loading_resources(preferences.pop('counterbalance'), locations)
            water = auxiliary['water_source']
            counterplates = {auxiliary['plate'], *auxiliary.get('alternative_plates', {})}
            reserved = [row for row in locations if row['labware'] in counterplates
                        or (row['labware'] == water['labware'] and
                            (auxiliary['source_geometry'] or row['well'] == water['well']))]
            occupied = {(row['labware'], row['occupancy_group']) for row in reserved if row.get('occupancy_group')}
            locations = [row for row in locations if row not in reserved and (row['labware'], row.get('occupancy_group')) not in occupied]
        if not isinstance(preferences, dict) or set(preferences) - {'fixed', 'preferred'}:
            raise ValueError('SETUP_PREFERENCES_INVALID')
        ids = {d['allocation_id'] for d in demands}
        if len(ids) != len(demands):
            raise ValueError('SETUP_ALLOCATION_DUPLICATE')
        declared = catalogue.get('preferred_bindings', {})
        if not isinstance(declared, dict):
            raise ValueError('SETUP_PREFERENCES_INVALID')
        defaults = {key: deepcopy(value) for key, value in declared.items() if key in ids}
        for values in [*preferences.values(), defaults]:
            if not isinstance(values, dict) or set(values) - ids:
                raise ValueError('SETUP_PREFERENCES_INVALID')
            for address in values.values():
                if (not isinstance(address, dict) or set(address) != {'labware', 'well'}
                        or any(type(v) is not str or not v for v in address.values())):
                    raise ValueError('SETUP_PREFERENCES_INVALID')
        fixed = preferences.get('fixed', {})
        preferred = {**defaults, **preferences.get('preferred', {})}
        units = {}
        for demand in demands:
            key = demand.get('carrier') or demand['allocation_id']
            units.setdefault(key, []).append(demand)
        choices = []
        for group in units.values():
            # An entire semantic plate is one allocation unit; never scatter its wells.
            options = []
            if group[0].get('carrier'):
                for labware in sorted({p['labware'] for p in locations}):
                    from .position_allocation import PhysicalLayoutMapping
                    rows = PhysicalLayoutMapping().allocate_sequence_to_columns(
                        group, [p for p in locations if p['labware'] == labware], self.compatible,
                        fixed, preferred, column_first=len(catalogue.get('pipetting_channels', ())) > 1)
                    if rows is not None:
                        options.append(rows)
            else:
                options = [[p] for p in locations if self.compatible(group[0], p)]
            options = [rows for rows in options if all(
                d['allocation_id'] not in fixed or fixed[d['allocation_id']] == {'labware': p['labware'], 'well': p['well']}
                for d, p in zip(group, rows))]
            options.sort(key=lambda rows: (
                -sum(preferred.get(d['allocation_id']) == {'labware': p['labware'], 'well': p['well']}
                     for d, p in zip(group, rows)),
                sum(p['capacity_uL'] - d['capacity_uL'] for d, p in zip(group, rows)
                    if d['kind'] == 'container'),
                tuple(order[p['labware'], p['well']] for p in rows)))
            if not options:
                raise self.explain_conflict('SETUP_NO_FEASIBLE_LOCATION', group, locations, fixed)
            choices.append((group, options))
        # Constrained units first, then stable input order; bounded complete search.
        choices.sort(key=lambda value: len(value[1]))
        budget = [10000]
        selected = self.assign(choices, 0, set(), {}, set(), budget)
        if selected is None:
            raise self.explain_conflict('SETUP_NO_FEASIBLE_LAYOUT', demands, locations, fixed)
        bindings, items = {}, []
        for demand in demands:
            location = selected[demand['allocation_id']]
            address = {'labware': location['labware'], 'well': location['well']}
            bindings[demand['allocation_id']] = address
            items.append({**deepcopy(demand), 'address': address, 'placement': deepcopy(location.get('placement', {})),
                          'model': location.get('model'), 'display': deepcopy(location.get('display', {})), 'selection': 'fixed' if demand['allocation_id'] in fixed else 'automatic',
                          'preferred_satisfied': demand['allocation_id'] not in preferred or preferred[demand['allocation_id']] == address})
        return {'bindings': bindings, 'items': items, 'candidates': deepcopy(locations),
                'loadout': self.loading_checklist(items) + (CounterbalanceLoading.describe_auxiliary_loadout(auxiliary) if auxiliary else []),
                **({'counterbalance': auxiliary} if auxiliary else {}),
                **({'layout': deepcopy(catalogue['layout'])} if catalogue.get('layout') is not None else {}),
                'supplies': deepcopy(catalogue.get('supplies', [])),
                **({'installed_fixtures': deepcopy(catalogue['installed_fixtures'])}
                   if catalogue.get('installed_fixtures') else {}),
                'scope': 'Declared layout and initial material only; not sensed inventory, calibration or collision proof'}

    def explain_conflict(self, code, demands, locations, fixed):
        """Describe declared constraints; never infer physical occupancy."""
        rows = []
        for demand in demands:
            address = fixed.get(demand['allocation_id'])
            candidates = [p for p in locations if self.compatible(demand, p)]
            rows.append({'allocation_id': demand['allocation_id'],
                'name': (f"{demand['carrier']} / {demand.get('well', '')}" if demand.get('carrier') else demand.get('name') or demand['allocation_id']),
                'fixed': deepcopy(address), 'required_capacity_uL': demand['capacity_uL'],
                'kind': demand['kind'], 'geometry': deepcopy(demand.get('geometry')),
                **({'processing_labware': demand['processing_labware']} if 'processing_labware' in demand else {}),
                'compatible_locations': [{'labware': p['labware'], 'well': p['well'],
                    'placement': deepcopy(p.get('placement', {}))} for p in candidates]})
        overlaps = {}
        for row in rows:
            if row['fixed']:
                key = (row['fixed']['labware'], row['fixed']['well'])
                overlaps.setdefault(key, []).append(row['name'])
        collisions = [(key, names) for key, names in overlaps.items() if len(names) > 1]
        if collisions:
            messages = []
            for key, names in collisions:
                location = next((p for p in locations if (p['labware'], p['well']) == key), {})
                placement = location.get('placement', {})
                label = f"track {placement['track']}, site {placement.get('site', '?')} ({key[0]} / {key[1]})" if placement.get('track') else f'{key[0]} / {key[1]}'
                messages.append(f"{', '.join(names)} are fixed to {label}")
            message = '; '.join(messages)
            action = 'Choose different positions or change a fixed placement to automatic.'
        elif code == 'SETUP_NO_FEASIBLE_LOCATION':
            message = '; '.join(f"{r['name']} requires {r['kind']} capacity {r['required_capacity_uL']} µL"
                + (f" and a location usable by all required processing steps ({', '.join(r['processing_labware']) or 'none'})"
                   if 'processing_labware' in r else '')
                + (f" at {r['fixed']['labware']} / {r['fixed']['well']}" if r['fixed'] else '') for r in rows)
            action = 'Check the selected position, declared availability, container capacity and plate geometry. Change the placement or configure compatible labware.'
        else:
            message = 'The declared positions cannot accommodate these items together: ' + ', '.join(r['name'] for r in rows)
            action = 'Free or configure compatible positions, or relax fixed placements. Wells from one plate must stay on that plate.'
        return WorkspacePlanningError(code, message + '. ' + action,
            [{'code': code, 'message': message, 'action': action, 'items': rows,
              'basis': 'declared_layout', 'physical_observation': False}])

    def loading_checklist(self, items):
        labware = {}
        for item in items:
            name = item['address']['labware']
            row = labware.setdefault(name, {'labware': name, 'model': item.get('model'),
                'placement': deepcopy(item.get('placement', {})), 'display': deepcopy(item.get('display', {})), 'containers': [],
                'instruction': 'Place or confirm this labware, then load the listed initial contents'})
            row['containers'].append({'name': item.get('name'), 'well': item['address']['well'],
                'volume_uL': item.get('initial_volume_uL', 0), 'contents': deepcopy(item.get('initial_contents', {}))})
        return list(labware.values())

    def assign(self, choices, index, occupied, selected, plates, budget):
        budget[0] -= 1
        if budget[0] < 0:
            raise ValueError('SETUP_SEARCH_LIMIT')
        if index == len(choices):
            return selected
        group, options = choices[index]
        for rows in options:
            # Multiple aspiration points can share a single physical liquid container.
            keys = {(p['labware'], p.get('occupancy_group', p['well'])) for p in rows}
            labware = {p['labware'] for p in rows}
            whole_plate = group[0].get('carrier') is not None
            if (len(keys) != len(rows) or keys & occupied or labware & plates
                    or whole_plate and any(name in labware for name, _ in occupied)):
                continue
            answer = self.assign(choices, index + 1, occupied | keys,
                {**selected, **{d['allocation_id']: p for d, p in zip(group, rows)}},
                plates | labware if whole_plate else plates, budget)
            if answer is not None:
                return answer
        return None
