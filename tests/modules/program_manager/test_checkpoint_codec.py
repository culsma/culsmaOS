"""Checkpoint persistence preserves accounting types, not only their JSON values."""
from collections import Counter

import pytest
from culsma.runtime.context.checkpoint import CheckpointError, RuntimeCheckpoint
from culsma.runtime.material import accounting
from culsma_os.lifecycle_manager.run.checkpoint import RunCheckpoint
from culsma_os.program_manager.models import EffectResolution, HostContractError
from culsma_os.scheduler.rounds.acknowledged_batches import BatchStageCodec
from culsma_os.system.layout.models import ResolvedContainerRef


def test_run_and_batch_records_keep_separate_type_contracts():
    run, batch = RunCheckpoint(), BatchStageCodec()
    decision = EffectResolution('effect', 'evidence', 'registration', 'state', 'simulation', 'OK', {})
    reference = ResolvedContainerRef('demo')
    run_record = run.dumps(decision)
    batch_record = batch.dumps(reference)
    assert run.loads(run_record) == decision
    assert batch.loads(batch_record) == reference
    with pytest.raises(HostContractError, match='HOST_CHECKPOINT_TYPE_UNSUPPORTED'):
        run.loads(batch_record)
    with pytest.raises(CheckpointError, match='RT_CHECKPOINT_TYPE_UNSUPPORTED'):
        batch.loads(run_record)
    for record in (run_record, batch_record):
        with pytest.raises(CheckpointError, match='RT_CHECKPOINT_TYPE_UNSUPPORTED'):
            RuntimeCheckpoint().loads(record)


def test_plain_mapping_fast_path_keeps_checkpoint_wire_format_and_isolation():
    codec = RunCheckpoint()
    source = {'a': [1, True, None, 'water'], 'b': {'v': 30}, 'c': (2,)}
    text = codec.dumps(source)
    assert text == ('{"t":"map","v":{"a":{"t":"list","v":[1,true,null,"water"]},'
                    '"b":{"t":"map","v":{"v":30}},"c":{"t":"tuple","v":[2]}}}')
    assert codec.encode_mapping(source) == codec.encode(source)
    restored = codec.loads(text)
    assert restored == source
    restored['a'].append(50)
    assert source['a'] == [1, True, None, 'water']
    with pytest.raises(HostContractError, match='HOST_CHECKPOINT_TYPE_UNSUPPORTED'):
        codec.encode_mapping({1: 'not a supported map key'})


def test_counter_codec_preserves_empty_and_compound_key_counters():
    codec = RunCheckpoint()
    for value in (Counter(), Counter({'water': 20}), Counter({('lot', None, 'volume_uL'): 30})):
        restored = codec.decode_counter(codec.encode_counter(value)['v'])
        assert type(restored) is Counter and restored == value
        assert restored['absent'] == 0
        roundtrip = codec.loads(codec.dumps(value))
        assert type(roundtrip) is Counter and roundtrip == value
    assert codec.fingerprint(Counter(a=1, b=2)) == codec.fingerprint(Counter(b=2, a=1))


@pytest.mark.parametrize('entries', [None, {}, [1], [['a']], [['a', 1], ['a', 2]],
                                     [['a', True]], [[{'t': 'list', 'v': []}, 1]]])
def test_counter_codec_rejects_malformed_or_ambiguous_entries(entries):
    with pytest.raises(HostContractError, match='HOST_CHECKPOINT_INVALID'):
        RunCheckpoint().decode_counter(entries)


def test_accounting_can_continue_after_checkpoint_roundtrip():
    original = accounting.MaterialAccounting()
    original.register_input_lot(accounting.InputLot(
        'lot', 'source', 'Water', 'fixture', accounting.MaterialQuantity(volume_uL=40), 'water'))
    codec = RunCheckpoint()
    restored = codec.loads(codec.dumps(original))
    assert type(restored) is type(original) and restored == original
    for value in (original, restored):
        value.record_movement(step_id='transfer', source='source', destination='target',
                              quantity=accounting.MaterialQuantity(volume_uL=30))
    assert restored == original
    assert restored.movements[0].lot_allocations['lot'].volume_uL == 30
    assert codec.loads(codec.dumps(restored)) == restored


def test_balance_key_keeps_named_fields_and_type_when_core_provides_it():
    if not hasattr(accounting, 'BalanceKey'):
        pytest.skip('Published core predates component-axis BalanceKey; run with current core sources too')
    key = accounting.BalanceKey('lot', None, 'volume_uL')
    codec = RunCheckpoint()
    restored, = codec.loads(codec.dumps(Counter({key: 10})))
    assert type(restored) is accounting.BalanceKey
    assert (restored.lot_id, restored.content_id, restored.axis) == tuple(key)
    with pytest.raises(HostContractError, match='HOST_CHECKPOINT_TYPE_UNSUPPORTED'):
        codec.decode({'t': 'object', 'c': 'UnknownBalanceKey', 'v': {}})
