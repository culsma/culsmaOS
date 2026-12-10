"""Inventory must remain usable without importing the workstation or its consumers."""
import ast
import subprocess
import sys

import pytest

from tests.support.paths import ROOT


def test_resource_manager_has_no_reverse_application_dependencies():
    for path in (ROOT / 'src/culsma_os/resource_manager').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            imports = ([node.module or ''] if isinstance(node, ast.ImportFrom)
                       else [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            assert not any(name.startswith('culsma_os.') and not name.startswith('culsma_os.resource_manager')
                           for name in imports), (path, imports)
            if isinstance(node, ast.ImportFrom):
                assert node.level <= 1, (path, node.module)


@pytest.mark.integration
def test_inventory_import_does_not_load_workstation_or_device_modules():
    code = '''
import sys
from culsma_os.resource_manager.interactors import InventoryAccounting
from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository
assert not any(name.startswith(('culsma_os.workspace_manager', 'culsma_os.device_manager')) for name in sys.modules)
InventoryAccounting().require({'tips': 1}, {}, {'tips': 1})
'''
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_workspace_loading_uses_inventory_accounting():
    source = (ROOT / 'src/culsma_os/workspace_manager/state/loading.py').read_text()
    tree = ast.parse(source)
    assert any(isinstance(n, ast.ImportFrom) and n.module == 'culsma_os.resource_manager.interactors'
               and any(a.name == 'InventoryAccounting' for a in n.names) for n in ast.walk(tree))
