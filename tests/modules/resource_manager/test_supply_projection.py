from decimal import Decimal
import json

import pytest

from culsma_os.resource_manager.interactors import SupplyProjection
from culsma_os.resource_manager.models import ConsumableRequirement, StockBasis, SupplyEstimate, SupplyKind


def test_repeated_pickups_keep_the_initial_stock_and_racks_separate():
    projection = SupplyProjection()
    stock = {'available_from_records': 5, 'remaining_upper_bound': 10}
    projection.add_pickups(ConsumableRequirement('left', 2), stock)
    projection.add_pickups(ConsumableRequirement('right', 2), {'remaining_upper_bound': 1})
    projection.add_pickups(ConsumableRequirement('left', 1), stock)
    assert projection.counts() == {
        'left': {'initial': 5, 'required': 3, 'remaining': 2},
        'right': {'initial': 1, 'required': 2, 'remaining': -1},
    }
    assert [row['basis'] for row in projection.estimates()] == ['recorded', 'upper_bound']
    assert stock == {'available_from_records': 5, 'remaining_upper_bound': 10}
    assert SupplyProjection().counts() == {}


def test_unknown_availability_is_distinct_from_an_empty_rack():
    projection = SupplyProjection()
    projection.add_pickups(ConsumableRequirement('a', 1), {})
    projection.add_pickups(ConsumableRequirement('b', 1), {'available_from_records': 0})
    unknown, empty = projection.estimates()
    assert unknown['basis'] == 'unknown' and unknown['initial'] is None and unknown['remaining'] is None
    assert empty['basis'] == 'recorded' and empty['initial'] == 0 and empty['remaining'] == -1


def test_decimal_water_demand_does_not_change_piece_counts_or_merge_by_name():
    projection = SupplyProjection()
    projection.add_pickups(ConsumableRequirement('stock', 1), {'available_from_records': 3})
    water = projection.water('stock', 'A1', 1, [0.1, 0.2])
    assert water.required == Decimal('0.3')
    assert water.remaining == Decimal('0.7')
    rack, liquid = json.loads(json.dumps(projection.estimates(water)))
    assert (rack['required'], rack['unit']) == (1, 'piece')
    assert liquid == {'kind': 'counterbalance_water', 'resource_id': 'stock', 'well': 'A1',
                      'basis': 'declared', 'unit': 'uL', 'initial': 1, 'required': 0.3, 'remaining': 0.7}
    assert projection.water('stock', 'A1', 2, []).remaining == 2
    assert projection.counts()['stock']['required'] == 1


@pytest.mark.parametrize('bad', [True, -1, float('nan'), float('inf'), '1'])
def test_invalid_volume_is_rejected_before_summing(bad):
    with pytest.raises(ValueError, match='SUPPLY_VOLUME_INVALID'):
        SupplyProjection.water('source', '1', 10, [2, bad])


def test_quantity_and_source_contracts_are_checked():
    with pytest.raises(ValueError, match='SUPPLY_COUNT_INVALID'):
        SupplyEstimate(SupplyKind.PIPETTE_TIP, 'rack', StockBasis.RECORDED, 2, 0.5)
    with pytest.raises(ValueError, match='SUPPLY_ESTIMATE_INVALID'):
        SupplyEstimate('pipette_tip', 'rack', StockBasis.RECORDED, 2, 1)
    with pytest.raises(ValueError, match='SUPPLY_VOLUME_INVALID'):
        SupplyProjection.water('source', '', 10, [1])
