"""Device discovery is identical for built-in history and newly installed plugins."""
import ast
from importlib.metadata import entry_points
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.driver_framework.models import DriverLoadError
from tests.support.paths import ROOT


def test_host_does_not_import_vendor_implementations():
    for path in (ROOT / 'src/culsma_os').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            names = ([node.module or ''] if isinstance(node, ast.ImportFrom)
                     else [v.name for v in node.names] if isinstance(node, ast.Import) else [])
            assert not any(n.startswith(('culsma_opentrons', 'culsma_driver_hamilton', 'culsma_hamilton_os'))
                           for n in names), path
    assert OSApplicationFactory().session_factories == {}


@pytest.mark.parametrize('name', ['new-vendor-device', 'opentrons-simulator', 'hamilton-venus'])
def test_plugin_discovery_has_no_vendor_default_or_cached_factory(monkeypatch, name):
    factory = Mock()
    entry = Mock()
    entry.load.return_value = lambda: factory
    installed = [entry]
    calls = []

    def discover(**selection):
        calls.append(selection)
        return installed.copy()

    monkeypatch.setattr('culsma_os.bootstrap.entry_points', discover)
    app = OSApplicationFactory()
    context = SimpleNamespace(driver_name=name)
    assert app.device_factory(context) is factory
    assert calls == [dict(group='culsma.os_devices', name=name)]
    installed.clear()
    with pytest.raises(DriverLoadError, match='OS_DEVICE_NOT_SUPPORTED'):
        app.device_factory(context)
    installed.extend([entry, entry])
    with pytest.raises(DriverLoadError, match='OS_DEVICE_NOT_SUPPORTED'):
        app.device_factory(context)
    assert entry.load.call_count == 1


def test_explicit_factory_injection_remains_available(monkeypatch):
    def unexpected(**selection):
        raise AssertionError('Injected factories must not use plugin discovery')

    monkeypatch.setattr('culsma_os.bootstrap.entry_points', unexpected)
    factory = object()
    assert OSApplicationFactory(session_factories={'test': factory}).device_factory(
        SimpleNamespace(driver_name='test')) is factory


@pytest.mark.parametrize('name,owner', [
    ('hamilton-venus', 'culsma_driver_hamilton.integrations.culsma_os.providers'),
    ('opentrons-simulator', 'culsma_opentrons.integrations.culsma_os.providers'),
])
def test_installed_device_entry_is_owned_by_its_driver(name, owner):
    entries = list(entry_points(group='culsma.os_devices', name=name))
    assert len(entries) == 1
    assert entries[0].module == owner
    factory = OSApplicationFactory().execution_factory(name)
    assert type(factory).__module__ == owner
    assert callable(factory.build)
