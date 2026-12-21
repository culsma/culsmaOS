from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import NamedTuple, NotRequired, Protocol, TypedDict

@dataclass(frozen=True)
class SupplyReplacementRequest:
    action: str = 'show'
    request_id: str | None = None
    expected_revision: str | None = None
    resource_id: str | None = None
    positions: list[str] | None = None
    simulation_acknowledged: bool = False


class SupplyReplacementError(ValueError):
    def __init__(self, code, kind='conflict'):
        super().__init__(code)
        self.code, self.kind = code, kind


class SupplyReplacementPort(Protocol):
    """Optional driver-owned simulation stock boundary; no vendor types cross it."""
    def describe(self) -> dict: ...
    def replace(self, request_id: str, expected_revision: str, positions: list[str]) -> dict: ...
    def receipt(self, request_id: str, token: str, resource: str) -> dict | None: ...


@dataclass(frozen=True)
class ConsumableQuantity:
    """One rack or other consumable. None means only the count is known."""
    resource_id: str
    quantity: int
    positions: tuple[str, ...] | None = None

    def __post_init__(self):
        if (not isinstance(self.resource_id, str) or not self.resource_id.strip()
                or type(self.quantity) is not int or self.quantity < 0):
            raise ValueError('STATION_USAGE_INVALID')
        if self.positions is not None and (not self.valid_positions(self.positions)
                                           or len(self.positions) != self.quantity):
            raise ValueError('STATION_USAGE_POSITIONS_INVALID')

    @staticmethod
    def valid_positions(values):
        return (isinstance(values, tuple) and all(isinstance(p, str) and p.strip() for p in values)
                and len(values) == len(set(values)))


@dataclass(frozen=True)
class ConsumableRequirement(ConsumableQuantity):
    """Planned fresh pickups, never evidence of consumption."""


@dataclass(frozen=True)
class ConsumableUsage(ConsumableQuantity):
    """Confirmed returns are a subset of pickups and never replenish stock."""
    returned_positions: tuple[str, ...] = ()

    def __post_init__(self):
        super().__post_init__()
        if (not self.valid_positions(self.returned_positions)
                or not set(self.returned_positions).issubset(self.positions or ())):
            raise ValueError('STATION_TIP_RETURNS_INVALID')


class SupplyKind(StrEnum):
    PIPETTE_TIP = 'pipette_tip'
    COUNTERBALANCE_WATER = 'counterbalance_water'


class SupplyUnit(StrEnum):
    PIECE = 'piece'
    MICROLITER = 'uL'


class StockBasis(StrEnum):
    RECORDED = 'recorded'
    DECLARED = 'declared'
    UPPER_BOUND = 'upper_bound'
    UNKNOWN = 'unknown'


@dataclass(frozen=True)
class SupplyEstimate:
    """One read-only projection. A source location is independent of the liquid's destination."""
    kind: SupplyKind
    resource_id: str
    basis: StockBasis
    initial: int | Decimal | None
    required: int | Decimal
    well: str | None = None

    def __post_init__(self):
        if (not isinstance(self.kind, SupplyKind) or not isinstance(self.basis, StockBasis)
                or not isinstance(self.resource_id, str) or not self.resource_id.strip()
                or (self.initial is None) != (self.basis is StockBasis.UNKNOWN)):
            raise ValueError('SUPPLY_ESTIMATE_INVALID')
        amounts = (self.required,) if self.initial is None else (self.required, self.initial)
        if self.kind is SupplyKind.PIPETTE_TIP:
            if self.well is not None or any(type(n) is not int or n < 0 for n in amounts):
                raise ValueError('SUPPLY_COUNT_INVALID')
        elif (not isinstance(self.well, str) or not self.well.strip()
              or any(not isinstance(n, Decimal) or not n.is_finite() or n < 0 for n in amounts)):
            raise ValueError('SUPPLY_VOLUME_INVALID')

    @property
    def unit(self) -> SupplyUnit:
        return SupplyUnit.PIECE if self.kind is SupplyKind.PIPETTE_TIP else SupplyUnit.MICROLITER

    @property
    def remaining(self) -> int | Decimal | None:
        return None if self.initial is None else self.initial - self.required

    def quantities(self):
        return {key: float(value) if isinstance(value, Decimal) else value
                for key, value in (('initial', self.initial), ('required', self.required),
                                   ('remaining', self.remaining))}

    def to_record(self):
        return {'kind': self.kind.value, 'resource_id': self.resource_id, 'well': self.well,
                'unit': self.unit.value, 'basis': self.basis.value, **self.quantities()}


class ConsumableFeedback(NamedTuple):
    details: dict
    items: tuple[ConsumableUsage, ...]
    valid: bool


class ConsumableHistory(TypedDict):
    consumption: dict[str, int]
    positions: dict[str, list[str]]
    returned_tip_positions: NotRequired[dict[str, list[str]]]


class ConsumableContract:
    """Conversions at the driver, journal and stock storage boundaries."""

    @staticmethod
    def quantities(items):
        return {item.resource_id: item.quantity for item in items}

    @staticmethod
    def positions(items):
        return {item.resource_id: list(item.positions) for item in items if item.positions is not None}

    @staticmethod
    def returns(items):
        return {item.resource_id: list(item.returned_positions) for item in items if item.returned_positions}

    @staticmethod
    def checked(items, kind):
        if (not isinstance(items, tuple) or not all(isinstance(item, kind) for item in items)
                or len({item.resource_id for item in items}) != len(items)):
            raise ValueError('OS_RESOURCE_REQUIREMENTS_INVALID' if kind is ConsumableRequirement else 'STATION_USAGE_INVALID')
        return items

    @staticmethod
    def position_map(values, counts, *, returns=False):
        if not isinstance(values, dict) or any(
                key not in counts or not isinstance(row, list) or (returns and not row)
                for key, row in values.items()):
            raise ValueError('STATION_TIP_RETURNS_INVALID' if returns else 'STATION_USAGE_POSITIONS_INVALID')
        return {key: tuple(row) for key, row in values.items()}

    @classmethod
    def requirements(cls, description) -> tuple[ConsumableRequirement, ...]:
        if "consumables" in description:
            if "resource_requirements" in description or "resource_positions" in description:
                raise ValueError('OS_RESOURCE_REQUIREMENTS_INVALID')
            return cls.checked(description["consumables"], ConsumableRequirement)
        counts = description.get('resource_requirements', {})
        if not isinstance(counts, dict):
            raise ValueError('OS_RESOURCE_REQUIREMENTS_INVALID')
        try:
            positions = cls.position_map(description.get('resource_positions', {}), counts)
            return tuple(ConsumableRequirement(key, amount, positions.get(key)) for key, amount in counts.items())
        except ValueError as error:
            raise ValueError('OS_RESOURCE_REQUIREMENTS_INVALID') from error

    @classmethod
    def projected(cls, requirements) -> tuple[ConsumableRequirement, ...]:
        if isinstance(requirements, dict):
            return cls.requirements({'resource_requirements': requirements})
        return cls.checked(requirements, ConsumableRequirement)

    @classmethod
    def from_plan(cls, plan) -> tuple[ConsumableRequirement, ...]:
        if isinstance(plan, ConsumablePlan):
            return plan.consumables
        return cls.requirements(plan.description)

    @classmethod
    def usage(cls, counts, payload) -> tuple[ConsumableUsage, ...]:
        return cls.from_maps(counts, payload.get('consumable_positions', {}), payload.get('returned_tip_positions', {}))

    @classmethod
    def from_maps(cls, counts, positions, returned) -> tuple[ConsumableUsage, ...]:
        if not isinstance(counts, dict):
            raise ValueError('STATION_USAGE_INVALID')
        positions = cls.position_map(positions, counts)
        returned = cls.position_map(returned, counts, returns=True)
        return tuple(ConsumableUsage(key, amount, positions.get(key), returned.get(key, ()))
                     for key, amount in counts.items())

    @classmethod
    def from_receipt(cls, receipt):
        items = getattr(receipt, 'consumables', None)
        if items is None:
            return cls.usage(receipt.consumed_resources, receipt.payload)
        return cls.checked(items, ConsumableUsage)

    @classmethod
    def normalize(cls, value, details) -> ConsumableFeedback:
        """Keep valid pickups on a bad return, and counts on a bad position report."""
        counts = value.get('consumed_resources', {})
        try:
            if 'consumables' in value:
                items = cls.checked(value['consumables'], ConsumableUsage)
                fields, items = cls.receipt_fields(details, value.get('consumed_resources'), items)
            else:
                fields, items = cls.receipt_fields(details, counts, None)
            return ConsumableFeedback(fields, items, True)
        except ValueError as error:
            fields = dict(details)
            fields['consumable_contract_error'] = str(error)
            rejected = {key: fields.pop(key) for key in ('consumable_positions', 'returned_tip_positions')
                        if key in fields}
            fields['invalid_consumables'] = rejected
            positions = rejected.get('consumable_positions')
            known = []
            for key, amount in counts.items() if isinstance(counts, dict) else ():
                try:
                    count = ConsumableUsage(key, amount)
                except ValueError:
                    continue
                if isinstance(positions, dict) and isinstance(positions.get(key), list):
                    try:
                        count = ConsumableUsage(key, amount, tuple(positions[key]))
                    except ValueError:
                        pass  # Keep the count without inventing a position.
                known.append(count)
            return ConsumableFeedback(fields, tuple(known), False)

    @classmethod
    def history(cls, items: tuple[ConsumableUsage, ...]) -> ConsumableHistory:
        row = ConsumableHistory(consumption=cls.quantities(items), positions=cls.positions(items))
        returned = cls.returns(items)
        if returned:
            row['returned_tip_positions'] = returned
        return row

    @classmethod
    def receipt_fields(cls, payload, counts, items):
        """Read legacy wire maps once. Keep only vendor details in the runtime payload."""
        if items is None:
            items = cls.usage(counts, payload)
        else:
            cls.checked(items, ConsumableUsage)
            if counts is not None or 'consumable_positions' in payload or 'returned_tip_positions' in payload:
                raise ValueError('EVIDENCE_CONFLICT')
        details = dict(payload)
        details.pop('consumable_positions', None)
        details.pop('returned_tip_positions', None)
        return details, items


class ConsumablePlan:
    """Snapshot requirements at preparation and keep the v1 description serializable."""
    description: dict
    consumables: tuple[ConsumableRequirement, ...]

    def __post_init__(self):
        items = ConsumableContract.requirements(self.description)
        object.__setattr__(self, 'consumables', items)
        if 'consumables' in self.description or items:
            description = dict(self.description)
            description.pop('consumables', None)
            description['resource_requirements'] = ConsumableContract.quantities(items)
            positions = ConsumableContract.positions(items)
            if positions:
                description['resource_positions'] = positions
            object.__setattr__(self, 'description', description)


class ConsumableReceipt:
    """Common read API for a normalized device result and its durable evidence."""
    consumables: tuple[ConsumableUsage, ...]

    @property
    def consumed_resources(self) -> dict[str, int]:
        return ConsumableContract.quantities(self.consumables)

    def _init_consumables(self, payload, counts, items):
        details, usages = ConsumableContract.receipt_fields(payload, counts, items)
        object.__setattr__(self, 'payload', details)
        object.__setattr__(self, 'consumables', usages)
