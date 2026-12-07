import base64
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile
import pytest
from culsma_os.software_updates.repository import SoftwareUpdates
from culsma_os.software_updates.packages import inspect_wheel, validate_dependencies
from culsma_os.software_updates.bootstrap import package_paths, selected_packages, update_storage_path


def test_update_storage_path_is_absolute_and_idempotent(tmp_path):
    root = update_storage_path(tmp_path / 'updates')
    assert root.is_absolute()
    assert update_storage_path(root) == root
    if sys.platform == 'win32':
        assert str(root).startswith('\\\\?\\')


@pytest.mark.integration
def test_long_package_paths_survive_stage_rename_selection_and_import(tmp_path):
    # Real station failure: staging had shorter paths than the final SHA256 directory.
    resource = 'profiles/labware/' + 'long_container_profile_' * 4 + '.json'
    _, manifest = make_wheel(tmp_path / 'upload', extra={
        'culsma_driver_hamilton/' + resource: '{"volume":2000}',
        'culsma_driver_hamilton-1.0.dist-info/licenses/src/deep/vendor/LICENSE.txt': 'license',
    })
    updates = SoftwareUpdates(tmp_path / ('station-' + 'x' * 40) / 'software-updates')
    staged = updates.stage(manifest, None)
    updates.select(staged['generation'], None)
    site = Path(package_paths(updates.root)[0])
    assert len(str(site / 'culsma_driver_hamilton' / resource)) > 260
    loader = Path(__import__('culsma_os.software_updates.bootstrap', fromlist=['x']).__file__)
    code = ("import runpy;runpy.run_path(%r)['activate_startup'](%r);"
            "import importlib.resources as r;print(r.files('culsma_driver_hamilton').joinpath(%r).read_text())"
            % (str(loader), str(updates.root), resource))
    assert json.loads(subprocess.check_output([sys.executable, '-I', '-c', code], text=True)) == {'volume':2000}


def make_wheel(root, version='1.0', requirements=(), extra=None):
    root.mkdir(exist_ok=True)
    name = 'culsma_driver_hamilton'
    info = name + '-' + version + '.dist-info'
    files = {
        name + '/__init__.py': 'VERSION = ' + repr(version) + '\n',
        name + '/profiles/example.json': '{"method":"blood"}',
        info + '/METADATA': 'Metadata-Version: 2.1\nName: culsma-driver-hamilton\nVersion: ' + version + '\nRequires-Python: >=3.11\n' + ''.join('Requires-Dist: ' + r + '\n' for r in requirements),
        info + '/WHEEL': 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
        info + '/entry_points.txt': '[culsma.os_devices]\nhamilton-venus = culsma_driver_hamilton:VERSION\n',
    }
    files.update(extra or {})
    rows = [[p, 'sha256=' + base64.urlsafe_b64encode(sha256(v.encode()).digest()).decode().rstrip('='), str(len(v.encode()))] for p, v in files.items()]
    out = io.StringIO();csv.writer(out).writerows([*rows, [info + '/RECORD', '', '']])
    files[info + '/RECORD'] = out.getvalue()
    path = root / (name + '-' + version + '-py3-none-any.whl')
    with zipfile.ZipFile(path, 'w') as archive:
        for p,v in files.items():archive.writestr(p, v)
    manifest = root / 'update.json'
    manifest.write_text(json.dumps({'schema':'culsma_software_update_v1','packages':[{'file':path.name,'sha256':sha256(path.read_bytes()).hexdigest()}]}))
    return path, manifest


@pytest.mark.integration
def test_stage_select_restart_and_rollback_preserve_base_and_user_files(tmp_path):
    package, manifest = make_wheel(tmp_path/'upload')
    state = tmp_path/'state';state.mkdir();(state/'deck.json').write_text('existing station')
    updates = SoftwareUpdates(state/'software-updates')
    staged = updates.stage(manifest, None)
    assert updates.status()['generation'] is None
    assert staged['packages']['culsma-driver-hamilton']['version'] == '1.0'
    selected = updates.select(staged['generation'], None)
    assert selected['restart_required']
    # A fresh process imports the selected wheel, not an already loaded development driver.
    loader = Path(__import__('culsma_os.software_updates.bootstrap', fromlist=['x']).__file__)
    code = "import runpy;runpy.run_path(%r)['activate_startup'](%r);import culsma_driver_hamilton;print(culsma_driver_hamilton.VERSION)" % (str(loader), str(updates.root))
    assert subprocess.check_output([sys.executable,'-I','-c',code], text=True).strip() == '1.0'
    package2, manifest2 = make_wheel(tmp_path/'next', '2.0')
    staged2 = updates.stage(manifest2, staged['generation'])
    updates.select(staged2['generation'], staged['generation'])
    assert updates.rollback(staged2['generation'])['generation'] == staged['generation']
    assert updates.rollback(staged['generation'])['generation'] is None
    assert (state/'deck.json').read_text() == 'existing station'
    assert package.exists() and package2.exists()


def test_hash_and_dependency_failures_leave_selection_unchanged(tmp_path):
    wheel, manifest = make_wheel(tmp_path/'upload', requirements=('missing-culsma-test-dependency>=9',))
    updates = SoftwareUpdates(tmp_path/'updates')
    with pytest.raises(ValueError,match='DEPENDENCY_INCOMPATIBLE'): updates.stage(manifest, None)
    assert updates.status()['generation'] is None
    with pytest.raises(ValueError,match='HASH_MISMATCH'): inspect_wheel(wheel, '0'*64)
    assert not list(updates.root.glob('packages/*'))


@pytest.mark.parametrize('bad', ['../outside.py','culsma_os/cli.py','culsma_driver_hamilton/evil.pth'])
def test_package_cannot_replace_other_components_or_escape(tmp_path, bad):
    wheel,_ = make_wheel(tmp_path, extra={bad:'bad'})
    with pytest.raises(ValueError,match='MEMBER_INVALID'):inspect_wheel(wheel, sha256(wheel.read_bytes()).hexdigest())
    assert not (tmp_path.parent/'outside.py').exists()


def test_compare_and_swap_and_changed_installation(tmp_path):
    _, manifest=make_wheel(tmp_path/'upload')
    updates=SoftwareUpdates(tmp_path/'updates');staged=updates.stage(manifest,None)
    with pytest.raises(ValueError,match='SELECTION_CHANGED'):updates.select(staged['generation'],'stale')
    updates.select(staged['generation'],None)
    site=Path(package_paths(updates.root)[0]);(site/'culsma_driver_hamilton/__init__.py').write_text('changed')
    with pytest.raises(ValueError,match='INSTALLED_FILE_CHANGED'):package_paths(updates.root)


def test_dependency_matrix_validates_python_and_component_versions():
    p={'version':'2','requires_python':'>=3.11','requires_dist':['culsma>=1.1']}
    with pytest.raises(ValueError,match='DEPENDENCY_INCOMPATIBLE'):validate_dependencies({'culsma-os':p},{'culsma':'1.0'})
    validate_dependencies({'culsma-os':p},{'culsma':'1.1'})


def test_mcp_update_requires_software_capability_and_workspace(tmp_path):
    from culsma_os.auth.models import CallerContext, ConsoleAccessError
    from culsma_os.software_updates.adapters import SoftwareUpdateInteractor, MCPSoftwareUpdateTools
    from types import SimpleNamespace
    owner=SoftwareUpdateInteractor(SimpleNamespace(execute=lambda _:CallerContext('reader',frozenset())),tmp_path/'updates',tmp_path/'workspace')
    with pytest.raises(ConsoleAccessError):owner.execute('test',{'action':'status'})
    owner.tokens=SimpleNamespace(execute=lambda _:CallerContext('owner',frozenset({'software:update'})))
    with pytest.raises(ValueError,match='OUTSIDE_WORKSPACE'):owner.execute('test',{'action':'stage','manifest_path':'../outside.json','expected_generation':None})
    adapter=MCPSoftwareUpdateTools();adapter.raw_credential='test';adapter.software_updates=owner
    assert adapter.software_update_status()['generation'] is None


def test_write_lock_releases_after_failure_and_handles_existing_file(tmp_path):
    owner = SoftwareUpdates(tmp_path / 'updates')
    owner.root.mkdir()
    (owner.root / 'write.lock').touch()
    with pytest.raises(RuntimeError):
        with owner.write_lock():
            with pytest.raises(ValueError, match='WRITE_IN_PROGRESS'):
                with owner.write_lock():
                    pytest.fail('must not acquire another writer lock')
            raise RuntimeError('interrupted preparation')
    with owner.write_lock():
        pass


def test_reverse_dependencies_only_check_changed_components(monkeypatch):
    from types import SimpleNamespace
    from culsma_os.software_updates import packages
    distributions = [
        SimpleNamespace(metadata={'Name':'culsma-os'}, version='1', requires=['culsma-driver-hamilton<2', 'unrelated-missing>=9']),
        SimpleNamespace(metadata={'Name':'culsma-driver-hamilton'}, version='1', requires=[]),
    ]
    monkeypatch.setattr(packages.metadata, 'distributions', lambda: distributions)
    record = {'version':'1.5', 'requires_python':'', 'requires_dist':[]}
    validate_dependencies({'culsma-driver-hamilton':record})
    with pytest.raises(ValueError, match='DEPENDENCY_INCOMPATIBLE'):
        validate_dependencies({'culsma-driver-hamilton':{**record, 'version':'2'}})


def test_dependency_metadata_respects_first_import_path(monkeypatch):
    from types import SimpleNamespace
    from culsma_os.software_updates import packages
    monkeypatch.setattr(packages.metadata, 'distributions', lambda: [
        SimpleNamespace(metadata={'Name':'culsma'}, version='1.0.12rc1', requires=[]),
        SimpleNamespace(metadata={'Name':'culsma'}, version='1.0.3', requires=[]),
    ])
    validate_dependencies({'culsma-driver-hamilton':{'version':'1', 'requires_python':'', 'requires_dist':['culsma>=1.0.11']}})


def test_mcp_uploaded_bundle_and_update_share_program_workspace(tmp_path, monkeypatch):
    from culsma_os.console.models import ConsoleSettings
    from culsma_os.console.providers import ConsoleApplicationFactory
    root = tmp_path / 'programs'
    root.mkdir()
    monkeypatch.setenv('CULSMA_OS_UPDATE_ROOT', str(tmp_path / 'updates'))
    settings = ConsoleSettings(tmp_path / 'station.sock', program_root=root,
        program_store=tmp_path / 'snapshots', drafts_path=tmp_path / 'drafts.sqlite3',
        home_path=tmp_path / 'home', file_root=tmp_path / 'different-installation-root')
    host = ConsoleApplicationFactory().build_mcp(settings)
    adapter = host.server
    adapter.raw_credential = 'Bearer ' + host.tokens.issue_automation_session()
    wheel, manifest = make_wheel(tmp_path / 'release')
    adapter.receive_files([{'path':p.name, 'data':base64.b64encode(p.read_bytes()).decode()}
                           for p in (wheel, manifest)], 'component-update')
    result = adapter.stage_software_update('component-update/update.json')
    assert result['status'] == 'staged'
    assert adapter.software_updates.workspace == root
    assert adapter.software_update_status()['generation'] is None


@pytest.mark.integration
def test_real_mcp_sdk_dispatches_update_commands(tmp_path):
    pytest.importorskip('mcp.server.mcpserver')
    import asyncio
    from types import SimpleNamespace
    from culsma_os.auth.models import CallerContext
    from culsma_os.software_updates.adapters import SoftwareUpdateInteractor
    from culsma_os.console.adapters.mcp import MCPServerAdapter
    from mcp.server.mcpserver.exceptions import ToolError
    owner = SoftwareUpdateInteractor(SimpleNamespace(execute=lambda _: CallerContext(
        'test', frozenset({'software:update'}))), tmp_path / 'updates', tmp_path)
    server = MCPServerAdapter(None, None, None, software_updates=owner).make_server('test')
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {'software_update_status','stage_software_update','select_software_update',
            'rollback_software_update'} <= names
    result = asyncio.run(server.call_tool('software_update_status', {}))
    assert 'next_application_start' in str(result)
    _, manifest = make_wheel(tmp_path / 'release')
    result = asyncio.run(server.call_tool('stage_software_update', {'manifest_path':'release/update.json'}))
    assert 'staged' in str(result)
    with pytest.raises(ToolError, match='UPDATE_MANIFEST_OUTSIDE_WORKSPACE'):
        asyncio.run(server.call_tool('stage_software_update', {'manifest_path':'../outside.json'}))


def test_select_rejects_corrupted_staged_package_before_changing_pointer(tmp_path):
    _, manifest = make_wheel(tmp_path / 'release')
    owner = SoftwareUpdates(tmp_path / 'updates')
    staged = owner.stage(manifest, None)
    record = staged['packages']['culsma-driver-hamilton']
    path = owner.root / 'packages' / record['sha256'] / 'site/culsma_driver_hamilton/__init__.py'
    path.write_text('broken package')
    with pytest.raises(ValueError, match='INSTALLED_FILE_CHANGED'):
        owner.select(staged['generation'], None)
    assert owner.status()['generation'] is None


def test_bootstrap_pins_one_generation_during_concurrent_selection(monkeypatch, tmp_path):
    from culsma_os.software_updates import bootstrap
    import os
    selections = iter([{'generation':'first', 'packages':{}}, {'generation':'second', 'packages':{}}])
    monkeypatch.setattr(bootstrap, 'selected_packages', lambda root: next(selections))
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setenv('PYTHONPATH', '')
    monkeypatch.setenv('CULSMA_OS_UPDATE_ROOT', '')
    monkeypatch.setenv('CULSMA_OS_RUNNING_GENERATION', '')
    bootstrap.activate_startup(tmp_path)
    assert os.environ['CULSMA_OS_RUNNING_GENERATION'] == 'first'
