"""Keep operation order; split at dependencies or device channel capacity."""
from dataclasses import replace
from .models import ChannelMember, ChannelBatch, PipettingBatches


class PipettingBatchPlanning:
    def plan_group(self, intents, channels, *, select_head=False):
        channels = tuple(channels)
        if not channels or len(set(channels)) != len(channels) or any(type(c) is not int or c < 1 for c in channels):
            raise ValueError('PIPETTING_CHANNEL_CAPABILITY_INVALID')
        identities = [i.step_id for i in intents]
        if not intents or len(set(identities)) != len(identities):
            raise ValueError('PIPETTING_MEMBER_IDENTITY_INVALID')
        batches, current = [], []
        for intent, aliquot_index in self.transfer_members(intents):
            if current and (len(current) == len(channels) or any(self.transfers_depend_on_each_other(i[0], intent) for i in current)):
                batches.append(self.assign_channels_to_transfers(current, channels))
                current = []
            current.append((intent,aliquot_index))
        if current:
            batches.append(self.assign_channels_to_transfers(current, channels))
        result = PipettingBatches(tuple(batches), self.independent_step_groups(intents) if select_head else ())
        self.validate_action_coverage(intents, result)
        return result

    def independent_step_groups(self, intents):
        """Keep material dependencies and producer boundaries across channel-sized batches."""
        groups, current = [], []
        sources, targets = set(), set()
        producer = None
        for intent in intents:
            incoming = {item.source.container_id for item in intent.aliquots}
            destination = intent.target.container_id
            owner = getattr(intent, 'producer_step_id', None)
            if current and (targets & incoming or destination in sources or destination in targets or owner != producer):
                if len(current) > 1:
                    groups.append(tuple(current))
                sources.clear()
                targets.clear()
                current = []
            current.append(intent.step_id)
            sources.update(incoming)
            targets.add(destination)
            producer = owner
        if len(current) > 1:
            groups.append(tuple(current))
        return tuple(groups)

    def transfer_members(self, intents):
        members=[]
        for intent in intents:
            if len(intent.aliquots)>1 and getattr(intent,'selection_kind',None)!='pipette_mix':
                members.extend((replace(intent,aliquots=(aliquot,)),index) for index,aliquot in enumerate(intent.aliquots))
            else:
                members.append((intent,None))
        return members

    def plan_operations(self, operations, channels, *, select_head=False):
        groups, transfers = [], []
        for operation in operations:
            if hasattr(operation.intent, 'aliquots'):
                transfers.append(operation.intent)
            elif transfers:
                groups.append(self.plan_group(transfers, channels, select_head=select_head))
                transfers=[]
        if transfers:
            groups.append(self.plan_group(transfers, channels, select_head=select_head))
        return PipettingBatches(tuple(b for g in groups for b in g.batches),
                                tuple(steps for g in groups for steps in g.independent_steps))

    def transfers_depend_on_each_other(self, earlier, later):
        earlier_sources = {a.source.container_id for a in earlier.aliquots}
        later_sources = {a.source.container_id for a in later.aliquots}
        a, b = earlier.target.container_id, later.target.container_id
        # Common sources are permitted; ordered material proposals still own quantities.
        return (a in later_sources or b in earlier_sources
                or getattr(earlier,'producer_step_id',None) != getattr(later,'producer_step_id',None))

    def assign_channels_to_transfers(self, intents, channels):
        return ChannelBatch(tuple(ChannelMember(i.step_id, c, aliquot) for (i,aliquot), c in zip(intents, channels)))

    def validate_action_coverage(self, intents, result):
        if [(m.step_id,m.aliquot_index) for b in result.batches for m in b.members] != [(i.step_id,a) for i,a in self.transfer_members(intents)]:
            raise ValueError('PIPETTING_BATCH_COVERAGE_INVALID')
        if any(len({m.channel for m in b.members}) != len(b.members) for b in result.batches):
            raise ValueError('PIPETTING_CHANNEL_REUSED')
