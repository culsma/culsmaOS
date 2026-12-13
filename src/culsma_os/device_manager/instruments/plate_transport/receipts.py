"""Translate and validate the plate transport receipt contract."""


class MovementReceipt:
    operation_kind = 'labware_move'
    requires_posting = True

    @classmethod
    def is_move_attempt(cls, attempt):
        return attempt.context.get('description', {}).get('operation_kind') == cls.operation_kind

    @staticmethod
    def batch_fields(description):
        intent = description['motion_intent']
        request = {key: intent[key] for key in ('step_id', 'labware', 'source', 'destination', 'position_revision')}
        return {'request': request, 'phases': {'move': 'returned'}}

    @classmethod
    def validate_completion(cls, attempt, evidence):
        if not cls.is_move_attempt(attempt):
            raise ValueError('MOTION_ATTEMPT_INVALID')
        description = attempt.context['description']
        expected = cls.batch_fields(description)
        if (not attempt.matches_evidence(evidence) or attempt.mode not in ('simulation', 'physical')
                or evidence.outcome != 'completed' or evidence.payload.get('operation_kind') != cls.operation_kind
                or any(evidence.payload.get(key) != value for key, value in expected.items())
                or (description.get('required_access')
                    and evidence.payload.get('completed_access') != description['required_access'])):
            raise ValueError('MOTION_COMPLETION_UNCONFIRMED')
        return description['motion_intent']
