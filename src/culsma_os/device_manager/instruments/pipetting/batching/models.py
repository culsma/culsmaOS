from dataclasses import dataclass


@dataclass(frozen=True)
class ChannelMember:
    step_id: str
    channel: int
    aliquot_index: int | None = None


@dataclass(frozen=True)
class ChannelBatch:
    members: tuple[ChannelMember, ...]


@dataclass(frozen=True)
class PipettingBatches:
    batches: tuple[ChannelBatch, ...]

    independent_steps: tuple[tuple[str, ...], ...] = ()

    def as_dict(self):
        return {'schema': 'culsma_channel_batches_v1', **({'independent_steps': list(self.independent_steps)} if self.independent_steps else {}), 'batches': [
            [{'step_id': m.step_id, 'channel': m.channel, **({'aliquot_index':m.aliquot_index} if m.aliquot_index is not None else {})} for m in b.members] for b in self.batches]}
