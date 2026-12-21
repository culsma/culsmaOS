import json
import sqlite3
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from culsma_os.driver_framework.interactors import NormalizedReceiptInteractor
from culsma_os.driver_framework.models import (
    ConsumableRequirement, ConsumableUsage, PlanContext, PreparedDevicePlan, ReceiptOutcome,
)
from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
from culsma_os.event_journal.models import ExecutionEvidence
from culsma_os.event_journal.repositories.evidence import SqliteEvidenceRepository
from culsma_os.resource_manager.interactors import InventoryUsageInteractor
from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository


def prepare(description):
    context = PlanContext('run', 'device', 'simulation', 'r', 'layout', 'calibration', ())
    return PreparedDevicePlan('effect', SimpleNamespace(step_id='step'), context, None, description)


def result(**fields):
    return dict(mode='simulation', configuration_revision='r', step_id='step', outcome='completed', **fields)


def test_requirements_snapshot_and_typed_input_have_the_same_wire_description():
    description = {'resource_requirements': {'rack': 1}, 'resource_positions': {'rack': ['A1']}}
    plan = prepare(description)
    description['resource_positions']['rack'].clear()
    description['resource_requirements']['rack'] = 0
    assert plan.consumables == (ConsumableRequirement('rack', 1, ('A1',)),)
    assert prepare({'consumables': plan.consumables}).description == plan.description
    assert replace(plan).consumables == plan.consumables
    with pytest.raises(ValueError, match='OS_RESOURCE_REQUIREMENTS_INVALID'):
        prepare({'consumables': (ConsumableUsage('rack', 1),)})
    with pytest.raises(ValueError, match='OS_RESOURCE_REQUIREMENTS_INVALID'):
        prepare({'consumables': plan.consumables * 2})
    with pytest.raises(ValueError, match='OS_RESOURCE_REQUIREMENTS_INVALID'):
        prepare({'resource_requirements': {'rack': 2}, 'resource_positions': {'rack': ['A1', 'A1']}})


def test_rack_identity_survives_driver_journal_and_inventory_replay():
    plan = prepare({})
    raw = result(consumed_resources={'first': 2, 'second': 1, 'third': 1},
                 payload={'vendor': 'ok', 'consumable_positions': {'first': ['A1', 'B1'], 'second': ['A1']},
                          'returned_tip_positions': {'first': ['A1']}})
    receipt = NormalizedReceiptInteractor().map(plan, raw)
    assert receipt.outcome is ReceiptOutcome.COMPLETED
    assert receipt.payload == {'vendor': 'ok'}
    assert receipt.consumables == (ConsumableUsage('first', 2, ('A1', 'B1'), ('A1',)),
                                   ConsumableUsage('second', 1, ('A1',)), ConsumableUsage('third', 1))
    db = sqlite3.connect(':memory:')
    journal = EvidenceInteractor(SqliteEvidenceRepository(db), None)
    stock = InventoryUsageInteractor(SqliteInventoryUsageRepository(db))
    attempt = journal.record_intent(plan, 'attempt')
    evidence = journal.normalize(attempt, receipt)
    assert evidence.consumables is receipt.consumables
    record = evidence.to_record()
    assert record['payload'] == raw['payload']
    assert record['consumed_resources'] == raw['consumed_resources']
    assert 'consumables' not in record
    raw['payload']['consumable_positions']['first'].clear()
    receipt.consumed_resources.clear()
    record['payload']['returned_tip_positions'].clear()
    journal.ingest(evidence)
    stock.record(evidence, 'device')
    restored = EvidenceInteractor(SqliteEvidenceRepository(db), None).find_evidence('effect')
    assert restored.outcome is ReceiptOutcome.COMPLETED
    assert type(restored.to_record()["outcome"]) is str
    assert restored == evidence == ExecutionEvidence.from_record(json.loads(json.dumps(asdict(evidence))))
    assert stock.recorded(restored, 'device')
    stock.record(restored, 'device')
    assert stock.known('device') == {'first': 2, 'second': 1, 'third': 1}
    assert stock.position_history('device', 'simulation') == [
        {'consumption': stock.known('device'), 'positions': {'first': ['A1', 'B1'], 'second': ['A1']},
         'returned_tip_positions': {'first': ['A1']}}]
    db.close()


def test_old_member_copy_does_not_own_the_parent_pickups_on_restart():
    db = sqlite3.connect(':memory:')
    journal = EvidenceInteractor(SqliteEvidenceRepository(db), None)
    attempt = journal.record_intent(prepare({}), 'child')
    member = ExecutionEvidence('child:receipt', 'run', attempt.effect_id, 'child', 'simulation',
                               'completed', {'shared_evidence_id': 'parent'}, {})
    old = member.to_record()
    old['payload'].update(consumable_positions={'rack': ['A1']}, returned_tip_positions={'rack': ['A1']})
    db.execute('INSERT INTO os_evidence VALUES(?,?,?)', (member.evidence_id, member.effect_id, json.dumps(old)))
    db.commit()
    restarted = EvidenceInteractor(SqliteEvidenceRepository(db), None)
    assert restarted.find_evidence(member.effect_id) == member
    restarted.ingest(member)
    assert restarted.known_consumption('device') == {}
    db.close()


@pytest.mark.parametrize('counts,fields,expected', [
    ({'a': 1}, {'consumable_positions': {'a': ['A1']}, 'returned_tip_positions': {'a': ['B1']}},
     (ConsumableUsage('a', 1, ('A1',)),)),
    ({'a': 1}, {'consumable_positions': {'a': '1'}}, (ConsumableUsage('a', 1),)),
    ({'a': 2}, {'consumable_positions': {'a': ['1', '1']}}, (ConsumableUsage('a', 2),)),
    ({'a': 1}, {'consumable_positions': {'b': ['A1']}}, (ConsumableUsage('a', 1),)),
    ({'a': 1, 'b': 1}, {'consumable_positions': {'a': ['A1'], 'b': ['A1', 'A1']}},
     (ConsumableUsage('a', 1, ('A1',)), ConsumableUsage('b', 1))),
    ({'a': True}, {}, ()), ({'a': -1}, {}, ()),
])
def test_bad_feedback_is_unknown_and_keeps_only_supported_facts(counts, fields, expected):
    receipt = NormalizedReceiptInteractor().map(prepare({}), result(consumed_resources=counts, payload=fields))
    assert receipt.outcome is ReceiptOutcome.UNKNOWN
    assert receipt.consumables == expected
    assert 'consumable_contract_error' in receipt.payload


def test_typed_receipt_rejects_duplicate_sources_and_planned_consumption():
    item = ConsumableUsage('rack', 0, ())
    mapper = NormalizedReceiptInteractor()
    receipt = mapper.map(prepare({}), result(consumables=(item,), payload={}))
    assert receipt.outcome is ReceiptOutcome.COMPLETED
    assert receipt.consumables == (item,)
    assert item != ConsumableUsage('rack', 0)
    for fields in [dict(consumables=(item, item)), dict(consumables=(ConsumableRequirement('rack', 0),)),
                   dict(consumables=(item,), consumed_resources={'rack': 0})]:
        assert mapper.map(prepare({}), result(payload={}, **fields)).outcome == 'unknown'
    with pytest.raises(ValueError):
        ConsumableUsage('rack', 1, ('A1',), ('A1', 'A1'))
    with pytest.raises(ValueError):
        ConsumableUsage('rack', 1, '1')


def test_legacy_receipt_with_positions_can_be_normalized_without_duplicate_fields():
    db = sqlite3.connect(':memory:')
    journal = EvidenceInteractor(SqliteEvidenceRepository(db), None)
    attempt = journal.record_intent(prepare({}), 'attempt')
    receipt = SimpleNamespace(**result(consumed_resources={'rack': 1},
                                       payload={'consumable_positions': {'rack': ['A1']}}))
    evidence = journal.normalize(attempt, receipt)
    assert evidence.consumables == (ConsumableUsage('rack', 1, ('A1',)),)
    assert evidence.payload == {}
    assert evidence.to_record()['payload'] == receipt.payload
    db.close()


def test_unrecognized_device_status_is_not_a_terminal_receipt():
    raw = result(payload={}, consumed_resources={'box': 1})
    raw['outcome'] = 'acknowledged'
    receipt = NormalizedReceiptInteractor().map(prepare({}), raw)
    assert receipt.outcome is ReceiptOutcome.UNKNOWN
    assert receipt.payload['execution_status'] == 'acknowledged'
    assert receipt.consumables == (ConsumableUsage('box', 1),)
    with pytest.raises(ValueError, match='EVIDENCE_OUTCOME_INVALID'):
        replace(receipt, outcome='acknowledged')
