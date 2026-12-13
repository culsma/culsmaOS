"""Release fields covered by a completed execution batch."""
from copy import deepcopy


class MagneticReleaseReceipt:
    operation_kind = 'magnetic_release'
    requires_posting = False

    @staticmethod
    def batch_fields(description):
        return {key: deepcopy(description[key]) for key in ('request', 'module_id', 'phases')}

    @classmethod
    def confirms_release(cls, activation, payload):
        description = activation.context['description']
        kind = description['retained_condition'].get('release_kind')
        phase = 'verify_removed' if kind in {'remove_labware', 'driver_managed_removal'} else 'disengage'
        return (payload.get('operation_kind') == cls.operation_kind
                and payload.get('module_id') == description['module_id']
                and payload.get('request', {}).get('producer_step_id') == activation.context['step_id']
                and payload.get('phases') == {phase: 'returned'})
