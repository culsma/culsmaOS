"""Check the OS compiler boundary using only the installed public driver."""
from hashlib import sha256

import pytest

from culsma_os.bootstrap import OSApplicationFactory


def build_reference_transfer_request():
    from culsma_driver_hamilton.compilation_models import (
        HamiltonHslProfile, HamiltonTransferCompilationRequest,
    )
    from culsma_driver_hamilton.models import MethodArtifact
    from culsma_driver_hamilton.operations import ResolvedContainerRef, TransferAliquot, TransferIntent
    from culsma_driver_hamilton.transfer_models import (
        HamiltonContainerBinding, HamiltonDeviceContext, HamiltonLiquidPosition,
    )

    source, target = (ResolvedContainerRef(f'test-reference::{name}') for name in ('source', 'target'))
    bindings = (
        HamiltonContainerBinding(source, HamiltonLiquidPosition('Source', 'A1')),
        HamiltonContainerBinding(target, HamiltonLiquidPosition('Target', 'A1')),
    )
    context = HamiltonDeviceContext(
        'test', bindings, 'ch1', 1, 300, 'Water', 'tips', 2, volume_resolution_uL=0.1,
    )
    layout = b'compile-only fixture'
    artifact = MethodArtifact('test.lay', 'application/octet-stream', layout, sha256(layout).hexdigest())
    profile = HamiltonHslProfile(
        'test', 'ch1', 1, artifact, 'tips',
        (HamiltonLiquidPosition('Tips', '1'), HamiltonLiquidPosition('Tips', '2')),
        HamiltonLiquidPosition('Waste', '1'), 2.5, 5, 2, 1,
    )
    transfers = tuple(
        TransferIntent(f'transfer-{i}', target, (TransferAliquot(source, volume),))
        for i, volume in enumerate((50, 100), start=1)
    )
    return HamiltonTransferCompilationRequest(transfers, context, profile)


class TestHamiltonCompile:
    def test_existing_hamilton_compiler_is_not_execution(self):
        pytest.importorskip('culsma_driver_hamilton')
        compiler = OSApplicationFactory().execution_factory('hamilton-venus').build_compiler()
        evidence = compiler.compile(build_reference_transfer_request())
        assert evidence.status == 'compiled'
        assert not evidence.physical_execution_supported
        hsl = evidence.result.artifacts[0].content.decode('ascii')
        assert hsl.count('CulsmaPipetting::Channel_Aspirate_002(') == 2
        assert hsl.count('CulsmaPipetting::Channel_Dispense_002(') == 2
