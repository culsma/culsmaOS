import pytest

from culsma_os.resource_manager.interactors import InventoryAccounting


def test_current_load_uses_latest_applied_record_in_requested_mode():
    first = dict(resource_id='tips', status='applied', baseline=2, positions=['1'])
    replacement = dict(first, baseline=3, positions=[])
    physical = dict(first, mode='physical', baseline=5)
    records = [first, replacement, physical, dict(first, status='applying'), dict(first, status='rejected')]
    inventory = InventoryAccounting()
    assert inventory.active_loads(records, 'simulation') == {'tips': replacement}
    assert inventory.active_loads(records, 'physical') == {'tips': physical}
    assert inventory.usage_since_load({'tips': 3}, {'tips': 2}, {'tips': replacement}) == {'tips': -1}


def test_loaded_capacity_only_changes_the_referenced_inventory():
    configured = {'small': 96, 'large': 24}
    loads = {'small': {'positions': ['65', '67']}, 'unrelated': {'positions': ['1']}}
    assert InventoryAccounting().capacities(configured, loads) == {'small': 2, 'large': 24}
    assert configured == {'small': 96, 'large': 24}


def test_new_stock_baseline_preserves_previous_usage_history():
    totals = {'small': 57, 'large': 3, 'previous_rack': 10}
    loads = {'small': {'baseline': 56}}
    assert InventoryAccounting().consumption({'small': 10, 'large': 24}, totals, loads) == {
        'small': 1, 'large': 3}
    assert totals == {'small': 57, 'large': 3, 'previous_rack': 10}
    with pytest.raises(ValueError, match='SUPPLY_ACCOUNTING_STALE'):
        InventoryAccounting().consumption({'small': 10}, totals, {'small': {'baseline': 58}})


def test_require_accepts_exact_remaining_stock_and_rejects_exhaustion():
    inventory = InventoryAccounting()
    inventory.require({'tips': 3}, {'tips': 2}, {'tips': 1})
    inventory.require({'tips': 3}, {'tips': 3}, {'tips': 0})
    with pytest.raises(ValueError, match='OS_CONSUMABLES_INSUFFICIENT'):
        inventory.require({'tips': 3}, {'tips': 3}, {'tips': 1})
    with pytest.raises(ValueError, match='OS_CONSUMABLES_INSUFFICIENT'):
        inventory.require({'tips': 3}, {}, {'missing': 1})


@pytest.mark.parametrize('requirements', [None, [], {'tips': -1}, {'tips': True}, {'tips': 0.5}, {1: 1}])
def test_require_rejects_invalid_counts(requirements):
    with pytest.raises(ValueError, match='OS_RESOURCE_REQUIREMENTS_INVALID'):
        InventoryAccounting().require({'tips': 3}, {}, requirements)
