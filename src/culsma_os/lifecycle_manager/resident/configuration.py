from ..repository import ResidentConfigurationRepository


class ResidentConfiguration:
    def __init__(self, repository: ResidentConfigurationRepository, connection):
        self.repository, self.connection = repository, connection
        self.fingerprint = None
        self.base_fingerprint = None
        self.in_flight = None
        self.candidate = None
        self.repository.initialize_activation()

    def restore(self, context):
        from dataclasses import replace
        from pathlib import Path
        active = self.repository.active()
        self.base_fingerprint = self.calculate_fingerprint(context)
        if active is None:
            return context
        if self.base_fingerprint not in {active['base_fingerprint'],active['fingerprint']}:
            raise ValueError('HOST_CONFIGURATION_MISMATCH')
        self.base_fingerprint = active['base_fingerprint']
        restored = replace(context,config_path=Path(active['config_path']))
        if self.calculate_fingerprint(restored) != active['fingerprint']:
            raise ValueError('HOST_CONFIGURATION_SNAPSHOT_CHANGED')
        return restored

    def describe(self, status, request_id=None):
        active = self.repository.active()
        return {'host':status.snapshot(),'active':{
            'fingerprint':self.fingerprint,
            'origin':({key:active[key] for key in ['draft_id','revision','title','configuration_fingerprint']} if active else None)},
            'receipt':self.public_receipt(self.repository.receipt(request_id))}

    def public_receipt(self, receipt):
        if receipt is None:
            return None
        return {key:receipt.get(key) for key in ['request_id','status','error','draft_id','revision','title','configuration_fingerprint']}

    def previous_request(self, request, context):
        import hashlib
        import json
        body = {'configuration':request.configuration,'origin':request.configuration_origin,
                'expected':request.configuration_fingerprint,'driver':request.driver}
        try:
            fingerprint = hashlib.sha256(json.dumps(body,sort_keys=True,allow_nan=False).encode()).hexdigest()
        except (ValueError,TypeError):
            raise ValueError('HOST_CONFIGURATION_INVALID') from None
        if not isinstance(request.request_id,str) or not request.request_id:
            raise ValueError('HOST_CONFIGURATION_INVALID')
        origin = request.configuration_origin
        if (not isinstance(request.configuration,dict) or not isinstance(origin,dict)
                or set(origin) != {'draft_id','revision','fingerprint','title'}
                or type(origin['revision']) is not int or origin['revision'] < 1
                or any(not isinstance(origin[key],str) or not origin[key] for key in ['draft_id','fingerprint','title'])):
            raise ValueError('HOST_CONFIGURATION_INVALID')
        encoded = json.dumps(request.configuration,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        if len(encoded)>1024 * 1024 or hashlib.sha256(encoded).hexdigest()!=origin['fingerprint']:
            raise ValueError('HOST_CONFIGURATION_INVALID')
        previous = self.repository.receipt(request.request_id)
        if previous is not None and previous['request_fingerprint'] != fingerprint:
            raise ValueError('HOST_CONFIGURATION_REQUEST_CONFLICT')
        return previous,fingerprint

    def request(self, request, context, status, preparation=None):
        import re
        if (not isinstance(request.request_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.request_id) is None
                or not isinstance(request.configuration,dict) or not isinstance(request.configuration_origin,dict)
                or set(request.configuration_origin) != {'draft_id','revision','fingerprint','title'}):
            raise ValueError('HOST_CONFIGURATION_INVALID')
        previous,fingerprint = self.previous_request(request,context)
        if previous is not None:
            return self.public_receipt(previous)
        if request.driver != context.driver_name:
            raise ValueError('HOST_CONFIGURATION_DRIVER_CHANGE_UNSUPPORTED')
        if request.configuration_fingerprint != self.fingerprint:
            raise ValueError('HOST_CONFIGURATION_STALE')
        path = self.repository.snapshot(context.database_path.parent/'configurations',request.configuration)
        if preparation is not None:
            preparation.validate(path, context.config_path)
        origin = request.configuration_origin
        record = {'config_path':str(path.resolve()),'base_fingerprint':self.base_fingerprint or self.fingerprint,
                  'expected_fingerprint':self.fingerprint,'driver':request.driver,'draft_id':origin['draft_id'],
                  'revision':origin['revision'],'title':origin['title'],'configuration_fingerprint':origin['fingerprint']}
        result = self.repository.prepare(request.request_id,fingerprint,record)
        status.request_rebuild(request.request_id)
        return self.public_receipt(result)

    def apply(self, request_id, context):
        from dataclasses import replace
        from pathlib import Path
        record = self.repository.receipt(request_id)
        target = replace(context,config_path=Path(record['config_path']), execution_selection=None)
        active = {key:record[key] for key in ['config_path','base_fingerprint','driver','draft_id','revision','title','configuration_fingerprint']}
        active['fingerprint'] = self.calculate_fingerprint(target)
        self.repository.starting(request_id)
        self.candidate = active
        self.in_flight = request_id
        return target

    def fail_rebuild(self, request_id):
        self.repository.settle(request_id,'failed','HOST_CONFIGURATION_START_FAILED')
        self.in_flight = None
        self.candidate = None

    def observe(self, status):
        if self.in_flight is None:
            return
        if status.ready and not status.error:
            record = self.repository.receipt(self.in_flight)
            self.repository.activate(self.in_flight, self.candidate, record['expected_fingerprint'])
            self.fingerprint = self.candidate['fingerprint']
            self.in_flight = None
            self.candidate = None
            status.activation_pending = False

    def calculate_fingerprint(self, context):
        import hashlib
        import json
        from culsma_os.system.state.storage import StationPathInteractor
        paths = StationPathInteractor()
        station_root = paths.station_root(context)
        value = {'driver': context.driver_name,
                 'config': context.config_path.read_text() if context.config_path else None,
                 'config_path': str(context.config_path.resolve()) if context.config_path else None,
                 'station': paths.station_id(context),
                 'station_root': str(station_root.resolve())}
        if context.execution_selection is not None:
            value['execution_selection'] = context.execution_selection.as_record()
        if context.workspace_config_path is not None:
            value['workspace_catalog'] = context.workspace_config_path.read_text()
            value['workspace_catalog_path'] = str(context.workspace_config_path.resolve())
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def bind(self, context):
        self.fingerprint = self.calculate_fingerprint(context)
        self.repository.bind(self.fingerprint)
        self.repository.interrupt_pending()

    def verify(self, context):
        expected = self.candidate['fingerprint'] if self.candidate is not None else self.fingerprint
        if self.calculate_fingerprint(context) != expected:
            raise ValueError('HOST_CONFIGURATION_MISMATCH')

    def close(self):
        self.connection.close()


class ConfigurationStockCheck:
    """Check a candidate against durable stock before stopping the current worker."""
    def __init__(self, snapshot_reader, state_for_configuration):
        self.snapshot_reader = snapshot_reader
        self.state_for_configuration = state_for_configuration

    def validate(self, path, previous_path=None):
        if self.snapshot_reader is None:
            return
        candidate = self.snapshot_reader.execute(path)
        target = self.state_for_configuration(path)
        counts = target.stock(candidate)
        consumption = {name: row['current_load_consumed'] for name, row in counts.items()
                       if row.get('current_load_consumed') is not None}
        invalid = [name for name, count in consumption.items()
                   if not 0 <= count <= counts[name]['loaded_capacity']]
        if invalid:
            raise ValueError('CONFIGURATION_CONSUMABLE_HISTORY_CONFLICT: ' + ', '.join(invalid))
        validate = getattr(self.snapshot_reader, 'validate_stock_transition', None)
        if validate is not None:
            if previous_path is not None and self.state_for_configuration(previous_path).system_id != target.system_id:
                previous_path = None
            validate(path, previous_path, consumption)
