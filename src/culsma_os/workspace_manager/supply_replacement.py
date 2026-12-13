"""Coordinate confirmed simulation replacements with the resident and driver."""
from culsma_os.auth.interactors import AuthorizedInteractor
from culsma_os.resource_manager.models import SupplyReplacementPort


class SupplyReplacement:
    """Resident-owned, guarded simulation replacement with durable two-store reconciliation."""
    def __init__(self, loads, guard, port: "SupplyReplacementPort | None", devices):
        self.loads, self.guard, self.port, self.devices = loads, guard, port, devices

    def close(self):
        self.loads.close()
        self.guard.close()

    def current(self, *, include_history=True):
        if self.port is None:return {'supported':False,'reason':'The installed driver has no consumable replacement port.'}
        view=self.port.describe()
        if not view.get('supported'):return view
        state = self.loads.current(view['device_id'], view['mode'], view['resource_id'],
                                   include_history=include_history)
        current = state['current_load']
        from hashlib import sha256
        import json
        view = {**view, **state, 'driver_revision': view['revision']}
        view['revision']=sha256(json.dumps({'driver':view['driver_revision'],'last':current['request_id'] if current else None},sort_keys=True).encode()).hexdigest()
        return view

    def restore_current_load(self, view):
        """Synchronize an explicit model declaration only inside a guarded write."""
        restore = getattr(self.port, 'restore_operator_loads', None)
        if restore is not None and view['current_load'] is not None:
            restore({view['resource_id']: view['current_load']})

    def require_settled(self):
        self.loads.require_settled()

    def baseline(self, view):
        resource=view['resource_id'];device=view['device_id'];report=self.devices.execute()
        row=next((d for d in report['devices'] if d['device_id']==device),None)
        counts=row['consumables'].get(resource) if row else None
        if counts is None or counts.get('status')!='recorded' or type(counts.get('known_consumed')) is not int:
            raise ValueError('SUPPLY_ACCOUNTING_UNAVAILABLE')
        consumed=counts.get('accounted_consumption', counts['known_consumed'])
        previous=view['current_load']['baseline'] if view['current_load'] else 0
        if consumed-previous!=len(view['stock']['used']):
            raise ValueError('SUPPLY_ACCOUNTING_MISMATCH')
        return consumed

    def execute(self, action, payload, origin, require_idle):
        from culsma_os.resource_manager.models import SupplyReplacementError
        if action=='show':return self.current()
        with self.guard.guard():
            old=self.loads.request(payload['request_id'])
            if action=='status':
                if old is None:raise SupplyReplacementError('SUPPLY_REQUEST_NOT_FOUND','not_found')
                return self.reconcile(old)
            if old is not None:
                if old['payload']!=payload or old['origin']!=origin:
                    raise SupplyReplacementError('SUPPLY_REQUEST_CONFLICT')
                return self.reconcile(old)
            require_idle()
            self.require_settled()
            view=self.current(include_history=False)
            if not view.get('supported') or view['mode']!='simulation':
                raise SupplyReplacementError('SUPPLY_SIMULATION_REPLACEMENT_UNSUPPORTED')
            if payload['expected_revision']!=view['revision'] or payload['resource_id']!=view['resource_id']:
                raise SupplyReplacementError('SUPPLY_PROFILE_STALE')
            positions=payload['positions']
            if not positions or len(positions)!=len(set(positions)) or not set(positions)<=set(view['position_choices']):
                raise SupplyReplacementError('SUPPLY_POSITIONS_INVALID','invalid_request')
            self.restore_current_load(view)
            view = self.current(include_history=False)
            record = self.loads.begin(payload, origin, view, self.baseline(view))
            try:
                receipt=self.port.replace(record['request_id'],view['driver_revision'],positions)
                return self.loads.accept_receipt(record,receipt)
            except Exception:
                return record  # Persisted intent retains isolation. Status only reads a receipt.

    def reconcile(self, record):
        if record['status']!='applying' or self.port is None:return record
        try:receipt=self.port.receipt(record['request_id'],record['driver_token'],record['resource_id'])
        except Exception:return record
        return self.loads.accept_receipt(record,receipt)


class SupplyInteractionInteractor(AuthorizedInteractor):
    required_capability='consumables:simulate'

    def __init__(self,tokens,resident):
        super().__init__(tokens)
        self.resident=resident

    def perform_authorized(self,caller,request):
        import re
        from dataclasses import asdict
        from culsma_os.resource_manager.models import SupplyReplacementRequest,SupplyReplacementError
        if not isinstance(request,SupplyReplacementRequest) or request.action not in {'show','replace','status'}:
            raise SupplyReplacementError('SUPPLY_REQUEST_INVALID','invalid_request')
        value=asdict(request)
        if request.action=='show':
            if any(value[k] is not None for k in ['request_id','expected_revision','resource_id','positions']) or request.simulation_acknowledged:
                raise SupplyReplacementError('SUPPLY_REQUEST_INVALID','invalid_request')
        else:
            if not isinstance(request.request_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.request_id) is None:
                raise SupplyReplacementError('SUPPLY_REQUEST_INVALID','invalid_request')
            if request.action=='replace':
                if (request.simulation_acknowledged is not True or not isinstance(request.expected_revision,str)
                        or re.fullmatch(r'[a-f0-9]{64}',request.expected_revision) is None
                        or not isinstance(request.resource_id,str) or not 1<=len(request.resource_id)<=256
                        or not isinstance(request.positions,list) or not 1<=len(request.positions)<=384
                        or any(not isinstance(p,str) or not 1<=len(p)<=128 for p in request.positions)):
                    raise SupplyReplacementError('SUPPLY_REQUEST_INVALID','invalid_request')
            elif any(value[k] is not None for k in ['expected_revision','resource_id','positions']) or request.simulation_acknowledged:
                raise SupplyReplacementError('SUPPLY_REQUEST_INVALID','invalid_request')
        try:return self.resident.execute({'action':'supply-'+request.action,'supply_change':value,'supply_origin':caller.subject})
        except SupplyReplacementError:raise
        except ValueError as e:
            code=str(e)
            if re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}',code) is None:code='SUPPLY_HOST_REJECTED'
            raise SupplyReplacementError(code,'conflict') from e
        except OSError as e:raise SupplyReplacementError('SUPPLY_HOST_UNAVAILABLE','unavailable') from e
        except ValueError as e:
            code=str(e)
            raise SupplyReplacementError(code if re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}',code) else 'SUPPLY_REQUEST_REJECTED') from e
