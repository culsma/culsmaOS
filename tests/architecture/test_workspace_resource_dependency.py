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
            assert not any(name.startswith('culsma_os.') and name != 'culsma_os.storage'
                           and not name.startswith('culsma_os.resource_manager')
                           for name in imports), (path, imports)
            if isinstance(node, ast.ImportFrom):
                assert node.level <= 1, (path, node.module)


@pytest.mark.integration
def test_inventory_import_does_not_load_workstation_or_device_modules():
    code = '''
import sys
from culsma_os.resource_manager.interactors import InventoryAccounting
from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository
assert not any(name.startswith(('culsma_os.workspace_manager', 'culsma_os.device_manager', 'culsma_os.system')) for name in sys.modules)
InventoryAccounting().require({'tips': 1}, {}, {'tips': 1})
'''
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_workspace_loading_uses_inventory_accounting():
    source = (ROOT / 'src/culsma_os/system/state/consumables.py').read_text()
    tree = ast.parse(source)
    assert any(isinstance(n, ast.ImportFrom) and n.module == 'culsma_os.resource_manager.interactors'
               and any(a.name == 'InventoryAccounting' for a in n.names) for n in ast.walk(tree))


def test_only_state_and_composition_root_can_construct_workstation_writers():
    root = ROOT / 'src/culsma_os'
    public_types = {'StationPathInteractor', 'ExecutionPermit', 'ResourceConflict', 'RunReleaseConfirmation'}
    for path in root.rglob('*.py'):
        if ((root / 'system/state') in path.parents or (root / 'resource_manager') in path.parents
                or path == root / 'bootstrap.py'):
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ''
                if 'system.state.' in module and not module.endswith(('.manager', '.models')):
                    assert {a.name for a in node.names} <= public_types, (path, module)
                assert not module.endswith('resource_manager.repository') and 'resource_manager.repositories' not in module, (path, module)
            if isinstance(node, ast.Call):
                call = ast.unparse(node.func)
                assert not call.endswith(('.evidence.ingest', '.evidence.record_stop', '.evidence.record_intent',
                    '.motion.register',
                    '.motion.reject', '.motion.record_intent', '.positions.register', '.positions.reject',
                    '.positions.record_intent', '.usage.record', '.usage.record_stop', '.usage.reconcile',
                    '.inventory.finish_import', '.journal.acknowledge',
                    '.record_usage')), (path, call)
                assert call != 'SystemStateManager', (path, call)
                if call == 'WorkspaceAddressBindings':
                    assert path == root / 'program_manager/placement/preview.py', path


def test_journal_never_posts_inventory_on_receipt_or_stop():
    for path in (ROOT / 'src/culsma_os/event_journal').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {'record_usage', 'record', 'synchronize_usage'}, path


def test_state_has_no_motion_planner_driver_or_run_recovery():
    state = ROOT / 'src/culsma_os/system/state'
    for path in state.rglob('*.py'):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or '').startswith((
                    'culsma_os.scheduler', 'culsma_os.recovery_manager', 'culsma_os.driver_framework',
                    'culsma_os.device_manager', 'culsma_os.program_manager', 'culsma_os.lifecycle_manager')), path
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {
                    'project_move', 'route_intents', 'dispatch_move', 'restore_supply_loads',
                    'restore_consumable_positions', 'reconcile_unfinished_runs'}, path


def test_planning_and_preview_have_no_workstation_writers():
    root = ROOT / 'src/culsma_os'
    for name in ('program_manager/placement/movement_planning.py', 'program_manager/placement/preview.py',
                 'device_manager/layout/placement.py'):
        for node in ast.walk(ast.parse((root / name).read_text())):
            if isinstance(node, ast.ImportFrom):
                assert 'state' not in (node.module or '').split('.')
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {'apply', 'register', 'record_intent', 'record_pending'}


def test_storage_package_preserves_driver_station_path_import():
    from culsma_os.workspace_manager.state.storage import StationPathInteractor
    from culsma_os.system.state.storage.connections import StationPathInteractor as Owner
    assert StationPathInteractor is Owner


def test_system_state_owns_placement_and_uses_execution_ownership_only_for_inspection():
    from culsma_os.system.state.manager import SystemStateManager
    from culsma_os.scheduler.access.occupancy import ResourceOccupancy
    from culsma_os.lifecycle_manager.interactors import RunFinalizationInteractor

    commands = {'begin', 'authorize_dispatch', 'settle', 'settle_stop', 'validate_permit'}
    assert commands <= vars(ResourceOccupancy).keys()
    assert not (commands | {'settle_run', 'reservations'}) & vars(SystemStateManager).keys()
    assert 'settle_run' in vars(RunFinalizationInteractor)
    assert {'get', 'update', 'record_intent', 'apply', 'apply_stop'} <= vars(SystemStateManager).keys()


def test_motion_dispatch_cannot_count_default_routes_separately():
    from inspect import getsource
    from culsma_os.scheduler.interactors import MotionSchedulerInteractor

    source = getsource(MotionSchedulerInteractor)
    assert 'before_steps' not in source
    assert 'self.motion.space' not in source
    assert 'self.motion.snapshot' not in source


def test_published_driver_address_is_the_device_layout_type():
    from culsma_os.workspace_manager.models import WorkspaceAddress
    from culsma_os.device_manager.layout.models import WorkspaceAddress as Owner
    assert WorkspaceAddress is Owner


def test_only_storage_names_the_simulation_database():
    root = ROOT / 'src/culsma_os'
    for path in (root / 'driver_framework' / 'execution_mode.py', root / 'bootstrap.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute):
                assert node.attr not in {'simulation_path', 'motion_state_database', 'with_name'}, path
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert 'motion-simulation-' not in node.value and 'simulator-' not in node.value, path
    driver = (root / 'driver_framework/execution_mode.py').read_text()
    assert 'motion_state_database' not in driver and 'sqlite3' not in driver


def test_only_system_state_interprets_attempt_ownership():
    root = ROOT / 'src/culsma_os'
    for path in root.rglob('*.py'):
        if (root / 'system/state') in path.parents or path == root / 'event_journal/interactors/evidence.py':
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                assert node.value != 'state_owner', path
            if isinstance(node, ast.keyword):
                assert node.arg != 'state_owner', path
