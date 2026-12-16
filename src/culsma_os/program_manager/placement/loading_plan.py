"""Build the run loading checklist from system layout assignments."""
from copy import deepcopy
from culsma_os.system.layout.catalogue import SystemLayout


class WorkspacePlanningInteractor:
    """Reserve auxiliary equipment and present the assigned containers for this run."""
    def __init__(self, layout: SystemLayout | None = None):
        self.layout = layout

    @staticmethod
    def initial_preferences(workspace, preferences=None):
        """Start with the selected program's addresses. Later operator edits replace the plan."""
        if not workspace or workspace.get('origin') != 'program':
            return preferences
        result = deepcopy(preferences) if preferences is not None else {}
        if not isinstance(result, dict):
            raise ValueError('SETUP_PREFERENCES_INVALID')
        fixed, preferred = result.get('fixed', {}), result.get('preferred', {})
        if not isinstance(fixed, dict) or not isinstance(preferred, dict):
            raise ValueError('SETUP_PREFERENCES_INVALID')
        result['fixed'] = {**{k: v for k, v in workspace['bindings'].items() if k not in preferred}, **fixed}
        return result

    def validate_catalogue(self, catalogue):
        current = SystemLayout.from_catalogue(catalogue)
        if self.layout is not None and not self.layout.matches(current):
            raise ValueError('SETUP_DEVICE_CAPABILITIES_MISMATCH: Layout differs from the active session.')
        if not catalogue['locations']:
            raise ValueError('SETUP_CATALOGUE_INVALID')
        return self.layout or current

    def plan(self, demands, catalogue, preferences=None):
        layout = self.validate_catalogue(catalogue)
        locations = deepcopy(catalogue['locations'])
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
        bindings, items = layout.allocate(demands, locations, preferences,
            column_first=len(catalogue.get('pipetting_channels', ())) > 1)
        return {'bindings': bindings, 'items': items, 'candidates': deepcopy(locations),
                'loadout': self.loading_checklist(items, auxiliary),
                **({'counterbalance': auxiliary} if auxiliary else {}),
                **({'layout': deepcopy(catalogue['layout'])} if catalogue.get('layout') is not None else {}),
                'supplies': deepcopy(catalogue.get('supplies', [])),
                **({'installed_fixtures': deepcopy(catalogue['installed_fixtures'])}
                   if catalogue.get('installed_fixtures') else {}),
                'scope': 'Declared layout and initial material only; not sensed inventory, calibration or collision proof'}

    def loading_checklist(self, items, auxiliary=None, *, review=None):
        labware = {}
        for item in items:
            name = item['address']['labware']
            row = labware.setdefault(name, {'labware': name, 'model': item.get('model'),
                'placement': deepcopy(item.get('placement', {})), 'display': deepcopy(item.get('display', {})), 'containers': [],
                'instruction': 'Place or confirm this labware, then load the listed initial contents'})
            row['containers'].append({'name': item.get('name'), 'well': item['address']['well'],
                'volume_uL': item.get('initial_volume_uL', 0), 'contents': deepcopy(item.get('initial_contents', {}))})
        rows = list(labware.values())
        if review:
            for row in rows:
                row['instruction'] = review
                for vessel in row['containers']:
                    vessel['expected_total'] = True
        if auxiliary:
            from culsma_os.device_manager.instruments.centrifuge.preparation.loading import CounterbalanceLoading
            rows.extend(CounterbalanceLoading.describe_auxiliary_loadout(auxiliary))
        return rows

    def validate_restart_locations(self, loadout, catalogue):
        """Check the selected addresses only. Never replace a vessel with a free alternative."""
        self.validate_catalogue(catalogue)
        locations = {(row['labware'], row['well']): row for row in catalogue['locations']}
        for row in loadout:
            for vessel in row['containers']:
                location = locations.get((row['labware'], vessel['well']))
                if (not location or location.get('available', True) is not True
                        or location.get('model') != row.get('model')
                        or location.get('placement', {}) != row.get('placement', {})):
                    raise ValueError('SETUP_PLAN_STALE')
