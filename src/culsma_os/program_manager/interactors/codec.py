"""JSON checkpoint codec with an explicit core type allowlist; never imports input types."""

from collections import Counter
from dataclasses import fields, is_dataclass
from hashlib import sha256
import json
from culsma.domains.separation import CentrifugeProgramOutput
from culsma.common.source import Span
from culsma.common.diagnostics import Diagnostic
from culsma.pipeline.plan_nodes import PlanProgram, PlanStep, ProtocolPlan
from culsma.runtime.state import RuntimeState
from culsma.runtime.event_log import RuntimeEvent
from culsma.runtime.material import accounting as accounting_types
from culsma.runtime.material.accounting import (
    MaterialAccounting,
    InputLot,
    MaterialQuantity,
    MaterialMovement,
)
from culsma.runtime.material.result import MaterialUpdateResult, MaterialMovementSpec
from culsma.runtime.executor import RunResult
from ..models import (
    PreparedRuntimeStep,
    PendingEffect,
    HostContractError,
    EffectResolution,
    RecordedEffect,
    HostedRunResult,
    PendingEffectGroup, GroupEffectResolution, RecordedEffectGroup,
)


CHECKPOINT_SCALAR_TYPES = frozenset((type(None), str, int, float, bool))
CHECKPOINT_TAG_KEYS = frozenset(('t', 'c', 'v'))


class RuntimeCheckpointCodecInteractor:
    enum_types = {CentrifugeProgramOutput.__name__: CentrifugeProgramOutput}

    types = {
        c.__name__: c
        for c in (
            Span,
            Diagnostic,
            PlanProgram,
            PlanStep,
            ProtocolPlan,
            RuntimeState,
            RuntimeEvent,
            MaterialAccounting,
            InputLot,
            MaterialQuantity,
            MaterialMovement,
            MaterialUpdateResult,
            MaterialMovementSpec,
            PreparedRuntimeStep,
            PendingEffect,
            EffectResolution,
            RecordedEffect,
            RunResult,
            HostedRunResult,
            PendingEffectGroup, GroupEffectResolution, RecordedEffectGroup,
        )
    }

    # The published core uses lot allocations; newer cores also retain component axes.
    named_tuple_types = {name: getattr(accounting_types, name) for name in ('BalanceKey',)
                         if hasattr(accounting_types, name)}
    types.update(named_tuple_types)

    def encode_counter(self, value):
        entries = [[self.encode(key), self.encode(amount)] for key, amount in value.items()]
        entries.sort(key=lambda pair: json.dumps(pair[0], sort_keys=True, separators=(',', ':')))
        return {'t': 'counter', 'v': entries}

    def decode_counter(self, entries):
        if not isinstance(entries, list):
            raise HostContractError('HOST_CHECKPOINT_INVALID')
        result = Counter()
        for entry in entries:
            if not isinstance(entry, list) or len(entry) != 2:
                raise HostContractError('HOST_CHECKPOINT_INVALID')
            key, amount = (self.decode(item) for item in entry)
            try:
                if key in result or type(amount) not in (int, float):
                    raise HostContractError('HOST_CHECKPOINT_INVALID')
                result[key] = amount
            except TypeError as error:
                raise HostContractError('HOST_CHECKPOINT_INVALID') from error
        return result

    def encode(self, value):
        kind = type(value)
        if kind in CHECKPOINT_SCALAR_TYPES:
            return value
        if kind is dict:
            return self.encode_mapping(value)
        if kind in (list, tuple):
            return {
                't': 'tuple' if kind is tuple else 'list',
                'v': [item if type(item) in CHECKPOINT_SCALAR_TYPES else self.encode(item) for item in value],
            }
        cls = self.enum_types.get(type(value).__name__)
        if cls is type(value):
            return {"t": "enum", "c": cls.__name__, "v": value.name}
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if (
            is_dataclass(value)
            and type(value).__name__ in self.types
            and self.types[type(value).__name__] is type(value)
        ):
            return {
                "t": "object",
                "c": type(value).__name__,
                "v": {
                    f.name: self.encode(getattr(value, f.name)) for f in fields(value)
                    if not (isinstance(value, PendingEffect)
                            and f.name in {'declaration_base_fingerprint', 'in_place_outputs'}
                            and getattr(value, f.name) is None)
                },
            }
        if type(value) is Counter:
            return self.encode_counter(value)
        if self.named_tuple_types.get(type(value).__name__) is type(value):
            return {'t': 'object', 'c': type(value).__name__,
                    'v': {name: self.encode(getattr(value, name)) for name in value._fields}}
        if isinstance(value, dict):
            return self.encode_mapping(value)
        if isinstance(value, (list, tuple)):
            return {
                "t": "tuple" if isinstance(value, tuple) else "list",
                "v": [self.encode(v) for v in value],
            }
        raise HostContractError(
            f"HOST_CHECKPOINT_TYPE_UNSUPPORTED: {type(value).__name__}"
        )

    def encode_mapping(self, value):
        encoded = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise HostContractError(f'HOST_CHECKPOINT_TYPE_UNSUPPORTED: {type(value).__name__}')
            encoded[key] = item if type(item) in CHECKPOINT_SCALAR_TYPES else self.encode(item)
        return {'t': 'map', 'v': encoded}

    def decode(self, value):
        if type(value) in CHECKPOINT_SCALAR_TYPES:
            return value
        if isinstance(value, (str, int, float, bool)):
            return value
        if not isinstance(value, dict) or not value.keys() <= CHECKPOINT_TAG_KEYS:
            raise HostContractError("HOST_CHECKPOINT_INVALID")
        if value.get("t") == "enum":
            cls = self.enum_types.get(value.get("c"))
            if cls is None or not isinstance(value.get("v"), str):
                raise HostContractError("HOST_CHECKPOINT_TYPE_UNSUPPORTED")
            try:
                return cls[value["v"]]
            except KeyError as error:
                raise HostContractError("HOST_CHECKPOINT_ENUM_INVALID") from error
        if value.get("t") == "object":
            cls = self.types.get(value.get("c"))
            if cls is None or not isinstance(value.get("v"), dict):
                raise HostContractError("HOST_CHECKPOINT_TYPE_UNSUPPORTED")
            return cls(**{k: self.decode(v) for k, v in value["v"].items()})
        if value.get('t') == 'counter':
            return self.decode_counter(value.get('v'))
        if value.get("t") == "map":
            return {k: v if type(v) in CHECKPOINT_SCALAR_TYPES else self.decode(v)
                    for k, v in value["v"].items()}
        if value.get("t") in {"list", "tuple"}:
            decoded = [v if type(v) in CHECKPOINT_SCALAR_TYPES else self.decode(v) for v in value["v"]]
            return tuple(decoded) if value["t"] == "tuple" else decoded
        raise HostContractError("HOST_CHECKPOINT_INVALID")

    def dumps(self, value):
        return json.dumps(
            self.encode(value), sort_keys=True, separators=(",", ":"), allow_nan=False
        )

    def loads(self, text):
        return self.decode(json.loads(text))

    def fingerprint(self, value):
        return sha256(self.dumps(value).encode()).hexdigest()
