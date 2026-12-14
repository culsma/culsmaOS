"""Read the labware catalogue and prepare layout edits through the driver."""
import json
from culsma_os.driver_framework.models import LabwareEditorPort


class ResidentLabwareInteractor:
    def __init__(self, editor: LabwareEditorPort, configuration, context):
        self.editor, self.configuration, self.context = editor, configuration, context

    def execute(self, request):
        self.configuration.verify(self.context)
        if request.configuration_fingerprint != self.configuration.fingerprint:
            raise ValueError('HOST_CONFIGURATION_STALE')
        if request.action == 'labware-catalogue':
            result = {'catalogue': self.editor.catalogue(self.context.config_path)}
            self.validate_catalogue(result['catalogue'])
        elif request.action == 'labware-prepare':
            result = self.editor.prepare(self.context.config_path, request.labware_change)
            if (not isinstance(result, dict) or (not {'configuration','layout'} <= set(result) or set(result)-{'configuration','layout','impact'})
                    or not isinstance(result['configuration'], dict)
                    or not isinstance(result['layout'], dict)):
                raise ValueError('LABWARE_PREPARATION_INVALID')
            if ('impact' in result and (not isinstance(result['impact'],list) or len(result['impact'])>128
                    or any(not isinstance(v,str) or len(v)>1024 for v in result['impact']))):
                raise ValueError('LABWARE_PREPARATION_INVALID')
        else:
            raise ValueError('LABWARE_REQUEST_INVALID')
        self.configuration.verify(self.context)
        if len(json.dumps(result, allow_nan=False).encode()) > 2 * 1024 * 1024:
            raise ValueError('LABWARE_RESPONSE_TOO_LARGE')
        return {**result, 'driver': self.context.driver_name,
                'configuration_fingerprint': self.configuration.fingerprint}

    def validate_catalogue(self, value):
        if (not isinstance(value, dict) or value.get('schema') != 'culsma_labware_catalogue_v1'
                or not isinstance(value.get('models'), list) or len(value['models']) > 2048
                or not isinstance(value.get('targets'), list) or len(value['targets']) > 4096):
            raise ValueError('LABWARE_CATALOGUE_INVALID')
        models, targets = set(), set()
        for row in value['models']:
            if (not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k] for k in ('id','label','category'))
                    or row['id'] in models):
                raise ValueError('LABWARE_CATALOGUE_INVALID')
            models.add(row['id'])
        for row in value['targets']:
            if (not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k] for k in ('id','parent','site','label'))
                    or row['id'] in targets or not isinstance(row.get('models'), list)
                    or any(not isinstance(m, str) or m not in models for m in row['models'])
                    or not isinstance(row.get('occupants'), list) or any(not isinstance(v, str) for v in row['occupants'])
                    or row.get('reason') is not None and not isinstance(row['reason'], str)
                    or not isinstance(row.get('kind', 'labware'), str)
                    or row.get('kind', 'labware') not in {'carrier','labware'}):
                raise ValueError('LABWARE_CATALOGUE_INVALID')
            if row.get('kind') == 'carrier':
                self.validate_carrier_target(row, models)
            targets.add(row['id'])

    def validate_carrier_target(self, row, models):
        if (len(row['occupants']) != 1 or not isinstance(row.get('current_model'), str)
                or row.get('span') is not None and (type(row['span']) is not int or not 1 <= row['span'] <= 256)
                or not isinstance(row.get('contents'), list) or any(not isinstance(v,str) for v in row['contents'])
                or not isinstance(row.get('blocked_models'), list)):
            raise ValueError('LABWARE_CATALOGUE_INVALID')
        for choice in row['blocked_models']:
            if (not isinstance(choice,dict) or not isinstance(choice.get('id'),str) or choice['id'] not in models
                    or not isinstance(choice.get('reason'),str)):
                raise ValueError('LABWARE_CATALOGUE_INVALID')
