import pytest

from culsma_os.lifecycle_manager.run.verification import CheckpointVerification


class TestCheckpointVerification:
    @pytest.mark.parametrize('capacity', [True, 0, -1, '8', 1.5])
    def test_invalid_capacity_rejects(self, capacity):
        with pytest.raises(ValueError, match='CHECKPOINT_CACHE_CAPACITY_INVALID'):
            CheckpointVerification(capacity)

    def test_only_identical_checkpoint_bytes_reuse_verification(self):
        cache = CheckpointVerification()
        original = '{"revision":1}'
        changed = '{"revision": 1}'
        assert not cache.is_verified(original)
        cache.remember(original)
        assert cache.is_verified(original)
        assert not cache.is_verified(changed)

    def test_recent_verification_is_retained_with_bounded_capacity(self):
        cache = CheckpointVerification(capacity=2)
        cache.remember('one')
        cache.remember('two')
        assert cache.is_verified('one')
        cache.remember('three')
        assert cache.is_verified('one') and cache.is_verified('three')
        assert not cache.is_verified('two')
