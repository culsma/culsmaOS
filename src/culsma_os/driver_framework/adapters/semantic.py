"""Expose OS effect handling through the public language contracts."""
from culsma.driver.interface import (
    DriverCapabilities, DriverCapabilityResult, DriverResult, DriverStepProposal,
    GroupDriverResult, PreparedDriverStep, PreparedExecutionGroup,
)


class LanguageActionAdapter:
    def __init__(self, effects):
        self.effects = effects

    @property
    def driver_capabilities(self) -> DriverCapabilities:
        return self.effects.driver_capabilities

    def check_prepared(self, proposal: DriverStepProposal) -> DriverCapabilityResult:
        return self.effects.check(proposal.driver_step)

    def execute_prepared(self, prepared: PreparedDriverStep) -> DriverResult:
        return self.effects.execute_prepared(prepared)

    def execute_group(self, group: PreparedExecutionGroup) -> GroupDriverResult:
        return self.effects.execute_group(group)
