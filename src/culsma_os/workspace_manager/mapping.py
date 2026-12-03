"""Allocate stable logical objects to physical wells without changing their identity."""
import re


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
