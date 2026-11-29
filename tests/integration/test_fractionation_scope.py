"""A fractionation context must not bypass the hosted device contract."""
import pytest
from culsma.runtime.state import init_state
from tests.support.processing_engine.processing_magnetic import MagneticFixture, DECLARATIONS


@pytest.mark.parametrize('program', [
    'density_gradient_program(axis=density,order=top_to_bottom,bins=3)',
    'chromatography_program(axis=retention_time,order=early_to_late,bins=3)',
])
def test_unsupported_fractionation_rejected_before_device_actions(tmp_path, program):
    source = DECLARATIONS + 'sample << [stock];with frac(sample=sample,program=' + program + ') {waste << [sample.contents[0]:20uL];}'
    plan, _, app = MagneticFixture().build(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert not result.ok
        assert any(d.code == 'HOST_OPERATION_UNSUPPORTED' and 'frac' in d.message for d in result.diagnostics)
        assert not app.host.gateway.port.session.backend.protocol.commands()
        assert not app.host.gateway.port.session.magnetic.receipts
    finally:
        app.close()


def test_density_gradient_coast_capability_is_required_before_dispatch(tmp_path):
    from tests.support.processing_engine.processing_centrifuge_separation import BASE, SeparationContractFixture
    fixture = SeparationContractFixture()
    source = BASE + """with env(duration=20min) {
        frac(sample=s, program=density_gradient_program(axis=DensityGradientAxis.DENSITY,
             order=DensityGradientOrder.TOP_TO_BOTTOM, bins=3, drive=400g))
             with constraint(ConstraintRequirement.PRESERVE_LAYERING);
    }"""
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert not result.ok
        assert any("PROCESSING_CENTRIFUGE_COAST_UNSUPPORTED" in d.message for d in result.diagnostics)
        assert not fixture.port.executions
    finally:
        app.close()


def test_only_layer_preservation_maps_to_coast_on_density_gradient():
    from culsma.domains.constraints import ConstraintRequirement as R
    from culsma_os.program_manager.interactors.separation_intents import (
        CentrifugeSeparationPreparationInteractor, DensityGradientPreparationInteractor,
    )
    gradient = DensityGradientPreparationInteractor()
    assert not gradient.requires_coast({})
    gate = {"constraint": {"requirements": [R.PRESERVE_LAYERING], "options": {}}}
    assert gradient.requires_coast(gate)
    with pytest.raises(ValueError, match="REQUIREMENT_UNSUPPORTED"):
        CentrifugeSeparationPreparationInteractor().requires_coast(gate)
    with pytest.raises(ValueError, match="REQUIREMENT_UNSUPPORTED"):
        gradient.requires_coast({"constraint": {"requirements": [R.PRESERVE_LAYERING, R.GENTLE]}})
