"""Selection and dependency checks keep fast tests independent of whole hosts."""
from pathlib import Path
from types import SimpleNamespace
import socket
import subprocess

import pytest

from culsma_os.bootstrap import OSApplicationFactory
from tests.support.layers import classify_test_layer, enforce_unit_boundaries, reject_integration_dependency
from tests.support.paths import station_layout_fixture


@pytest.mark.parametrize('path, expected', [
    ('/repo/tests/integration/test_example.py', ['integration']),
    ('/repo/tests/modules/program_manager/test_example.py', []),
    ('/repo/tests/architecture/test_example.py', []),
])
def test_directory_marks_only_real_integration_owner(path, expected):
    marks = []
    item = SimpleNamespace(path=Path(path), add_marker=marks.append)
    classify_test_layer(item)
    assert [mark.name for mark in marks] == expected


def test_unit_guard_rejects_host_process_and_socket_startup(monkeypatch):
    enforce_unit_boundaries(monkeypatch)
    assert OSApplicationFactory.build is reject_integration_dependency
    assert subprocess.Popen[bytes].__origin__ is subprocess.Popen
    assert subprocess.Popen.__init__ is reject_integration_dependency
    assert socket.socket.bind is reject_integration_dependency
    with pytest.raises(pytest.fail.Exception, match='UNIT_BOUNDARY'):
        OSApplicationFactory().build(None)
    with pytest.raises(pytest.fail.Exception, match='UNIT_BOUNDARY'):
        subprocess.Popen(['must-not-execute'])


def test_native_fixture_is_optional_only_when_not_configured(monkeypatch, tmp_path):
    monkeypatch.delenv('CULSMA_OS_TEST_HAMILTON_LAYOUT', raising=False)
    with pytest.raises(pytest.skip.Exception, match='Native import acceptance'):
        station_layout_fixture()
    path = tmp_path / 'fixture.lay'
    monkeypatch.setenv('CULSMA_OS_TEST_HAMILTON_LAYOUT', str(path))
    with pytest.raises(FileNotFoundError):
        station_layout_fixture()
    path.write_text('fixture')
    assert station_layout_fixture() == path


def test_asyncio_internal_socketpair_does_not_allow_application_binding():
    import asyncio

    async def compute():
        return 42

    assert asyncio.run(compute()) == 42
    left, right = socket.socketpair()
    with left, right:
        left.sendall(b'x')
        assert right.recv(1) == b'x'
    with socket.socket() as application:
        with pytest.raises(pytest.fail.Exception, match='UNIT_BOUNDARY'):
            application.bind(('127.0.0.1', 0))
