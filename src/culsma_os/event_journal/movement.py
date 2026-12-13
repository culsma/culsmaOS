"""Interpret the existing move evidence contract independently of station storage."""


class MovementReceipt:
    @staticmethod
    def is_move_attempt(attempt):
        return attempt.context.get("description", {}).get("operation_kind") == "labware_move"

    @classmethod
    def validate_completion(cls, attempt, evidence):
        if not cls.is_move_attempt(attempt):
            raise ValueError('MOTION_ATTEMPT_INVALID')
        desc = attempt.context["description"]
        intent = desc["motion_intent"]
        expected = {key: intent[key] for key in ("step_id", "labware", "source", "destination", "position_revision")}
        if (evidence is None or evidence.outcome != "completed" or evidence.mode != "simulation"
                or evidence.attempt_id != attempt.attempt_id or evidence.run_id != attempt.run_id
                or evidence.effect_id != attempt.effect_id or evidence.payload.get("operation_kind") != "labware_move"
                or evidence.payload.get("request") != expected
                or evidence.payload.get("phases") != {"move": "returned"}
                or (desc.get("required_access") and evidence.payload.get("completed_access") != desc["required_access"])):
            raise ValueError("MOTION_COMPLETION_UNCONFIRMED")
        return intent
