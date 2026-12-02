"""Explicit test layers; direct tests must not start a whole execution host."""
import socket
import subprocess
import sys

import pytest


def classify_test_layer(item):
    if '/tests/integration/' in item.path.as_posix():
        item.add_marker(pytest.mark.integration)


def reject_integration_dependency(*args, **kwargs):
    pytest.fail('UNIT_BOUNDARY: test starts an OS, simulator, service or subprocess; '
                'test the decision directly or mark the actual integration case explicitly')


def enforce_unit_boundaries(monkeypatch):
    from culsma_os.bootstrap import OSApplicationFactory
    monkeypatch.setattr(OSApplicationFactory, 'build', reject_integration_dependency)
    monkeypatch.setattr(subprocess, 'Popen', reject_integration_dependency)
    monkeypatch.setattr(socket.socket, 'bind', reject_integration_dependency)
    backend = sys.modules.get('culsma_opentrons.backend')
    if backend is not None:
        monkeypatch.setattr(backend.OfficialSimulatorBackend, '__init__', reject_integration_dependency)
