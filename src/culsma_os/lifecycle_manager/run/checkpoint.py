"""Run records wrap language-owned snapshots alongside OS decisions and device evidence."""
from culsma.runtime.context.checkpoint import RuntimeCheckpoint
from culsma.runtime.serialization import RuntimeCodec
from culsma_os.program_manager.models import (
    PreparedRuntimeStep,
    PendingEffect,
    HostContractError,
    EffectResolution,
    RecordedEffect,
    HostedRunResult,
    PendingEffectGroup, GroupEffectResolution, RecordedEffectGroup,
)


class RunCheckpoint(RuntimeCodec):
    types = {**RuntimeCodec.types, **{c.__name__: c for c in (
        PreparedRuntimeStep, PendingEffect, EffectResolution, RecordedEffect, HostedRunResult,
        PendingEffectGroup, GroupEffectResolution, RecordedEffectGroup,
    )}}

    @staticmethod
    def error(message):
        return HostContractError(message.replace("RT_CHECKPOINT_", "HOST_CHECKPOINT_"))

    def include_field(self, value, name):
        if isinstance(value, PendingEffect) and name in {"declaration_base_fingerprint", "in_place_outputs"}:
            return getattr(value, name) is not None
        return super().include_field(value, name)

    def dumps(self, value):
        if isinstance(value, dict) and value.get("context_version") == 1 and "scope_id" in value:
            value = dict(value)
            state = value.pop("state")
            if value.get("finished"):
                # The final report already owns the last language snapshot.
                if value.get("result") is None or value["result"].state != state:
                    raise HostContractError("HOST_CHECKPOINT_RESULT_MISMATCH")
            elif value.get("pending") is not None:
                value["language_context"] = RuntimeCheckpoint().export_context(state)
            elif state != value["initial_state"]:
                raise HostContractError("HOST_CHECKPOINT_INITIAL_MISMATCH")
        return super().dumps(value)

    def loads(self, text):
        data = super().loads(text)
        if isinstance(data, dict) and "scope_id" in data and "context_version" in data:
            if type(data["context_version"]) is not int or data["context_version"] != 1:
                raise HostContractError("HOST_CHECKPOINT_CONTEXT_VERSION_UNSUPPORTED")
            if "state" in data:
                raise HostContractError("HOST_CHECKPOINT_INVALID")
            if data.get("pending") is not None:
                try:
                    data["state"] = RuntimeCheckpoint().restore_context(data.pop("language_context"))
                except (KeyError, ValueError, TypeError) as error:
                    raise HostContractError("HOST_CHECKPOINT_INVALID") from error
            elif data.get("finished"):
                data["state"] = data["result"].state
            else:
                from copy import deepcopy
                data["state"] = deepcopy(data["initial_state"])
        return data

    def boundary_identity(self, data):
        """Detect changed checkpoints without executing the program to verify a read."""
        return self.fingerprint((data["scope_id"], data["plan_fingerprint"], data["initial_fingerprint"],
                                 data["state"], data["pending"], data["confirmed"]))
