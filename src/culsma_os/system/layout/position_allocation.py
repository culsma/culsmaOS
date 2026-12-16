"""Allocate stable logical objects to physical wells without changing their identity."""
import re
from copy import deepcopy

from culsma.domains.labware import PlateGeometry
from .models import WorkspaceAddress


class PhysicalLayoutMapping:
    def column_order(self, location):
        match = re.fullmatch(r'([A-Z]+)([1-9][0-9]*)', location['well'])
        if match is None:
            return (location['labware'], 0, location['well'])
        row = 0
        for letter in match[1]:
            row = row * 26 + ord(letter) - ord('A') + 1
        return (location['labware'], int(match[2]), row)

    def allocate_sequence_to_columns(self, demands, locations, compatible, fixed=None, preferred=None, *, column_first=True):
        """Bipartite matching preserves fixed loads and avoids greedy capacity failures."""
        fixed, preferred = fixed or {}, preferred or {}
        candidates = {}
        for demand in demands:
            identity = demand['allocation_id']
            rows = [p for p in locations if compatible(demand, p)
                    and (identity not in fixed or fixed[identity] == self.address(p))]
            rows.sort(key=lambda p: (preferred.get(identity) != self.address(p),
                                    False if column_first else p['well'] != demand.get('well'),
                                    self.column_order(p)))
            candidates[identity] = rows
        owners, selected = {}, {}
        # Reserve constrained/fixed objects first, retaining sequence order otherwise.
        order = sorted(demands, key=lambda d: (d['allocation_id'] not in fixed, len(candidates[d['allocation_id']])))
        for demand in order:
            if not self.assign_available_position(demand['allocation_id'], candidates, owners, selected, set()):
                return None
        return [selected[d['allocation_id']] for d in demands]

    def assign_available_position(self, identity, candidates, owners, selected, visited):
        # Prefer an unused position before relocating an earlier member of the sequence.
        rows = candidates[identity]
        for row in rows:
            key = row['labware'], row['well']
            if key not in owners:
                owners[key], selected[identity] = identity, row
                return True
        for row in rows:
            key = row['labware'], row['well']
            if key in visited:
                continue
            visited.add(key)
            if self.assign_available_position(owners[key], candidates, owners, selected, visited):
                owners[key], selected[identity] = identity, row
                return True
        return False

    def address(self, location):
        return {'labware': location['labware'], 'well': location['well']}


class WorkspacePlanningError(ValueError):
    """Portable planning evidence shared by App, API and MCP."""
    def __init__(self, code, message, diagnostics):
        self.code, self.message, self.diagnostics = code, message, diagnostics
        super().__init__(f'{code}: {message}')


class PositionAllocation:
    """Resolve run-scoped preferences and allocate compatible physical positions."""

    def __init__(self, layout):
        self.layout = layout

    def compatible(self, demand, location):
        if location.get('available', True) is not True:
            return False
        # A generic language container imposes no tube/plate shape requirement.
        # Candidates still come exclusively from driver-declared liquid locations.
        position = self.layout.resolve(WorkspaceAddress(location['labware'], location['well']))
        if not position.accepts(demand['kind']):
            return False
        if max(demand['capacity_uL'], demand.get('initial_volume_uL', 0)) > position.capacity_uL:
            return False
        if 'processing_labware' in demand and location['labware'] not in demand['processing_labware']:
            return False
        if demand.get('carrier') is not None:
            if demand.get('geometry') is None:
                try:
                    PlateGeometry(*position.geometry).validate_position(demand['well'])
                except (KeyError, TypeError, ValueError):
                    return False
                return True
            return position.geometry == tuple(demand['geometry'])
        return True

    def allocate(self, demands, locations, preferences, *, column_first):
        order = {(p['labware'], p['well']): n for n, p in enumerate(locations)}
        if not isinstance(preferences, dict) or set(preferences) - {'fixed', 'preferred'}:
            raise ValueError('SETUP_PREFERENCES_INVALID')
        ids = {d['allocation_id'] for d in demands}
        if len(ids) != len(demands):
            raise ValueError('SETUP_ALLOCATION_DUPLICATE')
        for values in preferences.values():
            if not isinstance(values, dict) or set(values) - ids:
                raise ValueError('SETUP_PREFERENCES_INVALID')
            for address in values.values():
                if (not isinstance(address, dict) or set(address) != {'labware', 'well'}
                        or any(type(v) is not str or not v for v in address.values())):
                    raise ValueError('SETUP_PREFERENCES_INVALID')
        fixed = preferences.get('fixed', {})
        preferred = preferences.get('preferred', {})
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
                    rows = PhysicalLayoutMapping().allocate_sequence_to_columns(
                        group, [p for p in locations if p['labware'] == labware], self.compatible,
                        fixed, preferred, column_first=column_first)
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
        return bindings, items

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
